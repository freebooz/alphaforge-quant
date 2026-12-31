"""Disconnected CN research run. Reads stdin only, no database writes, no promotion."""

import io
import sys
import hashlib
import json
import numpy as np
import pandas as pd
import torch
from afq import (
    rooms,
    data,
    cn_snapshot,
    cn_matrix,
    learning,
    model_temporal,
    model_evolution,
)


def replay(index, scores, returns, active, cost=0.001):
    # Observe t close, trade next open, hold to the following open. No future ranking.
    weights = np.zeros(returns.shape[1])
    nav = [1.0]
    for i, pred in zip(index, scores, strict=True):
        allowed = np.flatnonzero(active[i])
        best = allowed[np.argsort(pred[allowed])[-5:]]
        target = np.zeros_like(weights)
        target[best] = 0.2
        gross = target @ returns[i]
        nav.append(nav[-1] * (1 - cost * np.abs(weights - target).sum()) * (1 + gross))
        weights = target * (1 + returns[i]) / (1 + gross)
    nav[-1] *= 1 - cost * weights.sum()
    return dict(
        days=len(index),
        net=float(nav[-1] - 1),
        drawdown=float((np.array(nav) / np.maximum.accumulate(nav) - 1).min()),
    )


def run(payload):
    raw = data.validate(pd.read_parquet(io.BytesIO(payload)))
    room = rooms.current.get()
    names = sorted(cn_matrix.ALL)
    bundle = dict(workspace=room.schema, revision=cn_snapshot.latest(), mode="both")
    plan = learning.recipe(network="gru", cn_factors=names, cn_bundle=bundle)
    panel, cols, x, _ = learning.inputs(raw, plan)
    flags = x[:, :, [cols.index("observed_cn_" + k) for k in names]]
    dates = panel["open"].index
    active = panel["member"].iloc[:, :-1].to_numpy(dtype=bool)
    op = panel["open"]
    realised = (
        (op.shift(-2) + panel["dividend"].shift(-2))
        * panel["split"].shift(-2)
        / op.shift(-1)
        - 1
    ).to_numpy()
    returns = realised[:, :-1]
    if len(dates) < 2100 or not np.isfinite(realised[:-2]).all():
        raise ValueError("bad calendar")
    print(
        "study",
        hashlib.sha256(payload).hexdigest(),
        bundle["revision"],
        dates[0],
        dates[-1],
        x.shape,
        flush=True,
    )
    print(
        "observed",
        int((flags.sum((0, 1)) > 0).sum()),
        "device",
        torch.cuda.get_device_name(0),
        flush=True,
    )
    if not (flags.sum((0, 1)) > 0).all():
        raise ValueError("missing factor")
    a, b, c, end = [int(len(x) * v) for v in (0.63, 0.73, 0.85, 1.0)]
    # Fit feature scaling exclusively to the initial training window.
    fit = x[150 : a - 20][active[150 : a - 20]].astype(float)
    mean = np.nanmean(fit, axis=0)
    sd = np.nanstd(fit, axis=0).clip(min=1e-7)
    scaled = np.nan_to_num(((x - mean) / sd).clip(-7, 7), nan=0.0)
    scaled[~active] = 0
    X = torch.tensor(scaled, dtype=torch.float32, device="cuda")
    Y = torch.tensor(returns, dtype=torch.float32, device="cuda")

    def train(width, stop):
        torch.manual_seed(42)
        net = model_temporal.Sequence(X.shape[-1], "gru", 24, width).cuda()
        opt = torch.optim.AdamW(net.parameters(), lr=0.001)
        rows = np.argwhere(active[250 : stop - 20])
        rows[:, 0] += 250
        rows = torch.as_tensor(rows, device="cuda")
        offsets = torch.arange(1 - width, 1, device="cuda")
        for _ in range(3):
            net.train()
            for chunk in rows[torch.randperm(len(rows), device="cuda")].split(256):
                t, j = chunk.T
                signal = net(X[t[:, None] + offsets, j[:, None]])[:, 0]
                loss = torch.nn.functional.binary_cross_entropy_with_logits(
                    signal, (Y[t, j] > 0).float()
                )
                if not torch.isfinite(loss):
                    raise ValueError("nonfinite loss")
                opt.zero_grad()
                loss.backward()
                torch.nn.utils.clip_grad_norm_(net.parameters(), 1.0)
                opt.step()
        print("fit", width, len(rows), float(loss.detach()), flush=True)

        @torch.no_grad()
        def score(first, last):
            net.eval()
            ix = np.arange(first, last)
            preds = []
            for t in torch.as_tensor(ix, device="cuda").split(24):
                seq = X[t[:, None] + offsets].transpose(1, 2)
                preds.append(
                    net(seq.reshape(-1, width, X.shape[-1]))[:, 0]
                    .sigmoid()
                    .reshape(len(t), -1)
                    .cpu()
                    .numpy()
                )
            probs = np.concatenate(preds)
            result = replay(ix, probs, returns, active)
            result["brier"] = float(
                ((probs - (returns[ix] > 0)) ** 2)[active[ix]].mean()
            )
            return result

        return score

    incumbent = train(60, a)
    monitor = incumbent(a, b - 20)
    cfg = dict(
        network="gru",
        snapshot=bundle["revision"],
        experiment_window=60,
        monitor=dict(deteriorated=monitor["net"] < 0),
    )
    suggestion = model_evolution.propose(cfg, ["settled validation"])
    challenger = train(suggestion["window"], b)
    old, new = incumbent(b, c - 20), challenger(b, c - 20)
    improve = (
        new["net"] > old["net"]
        and new["brier"] < old["brier"]
        and new["drawdown"] >= old["drawdown"]
    )
    final = (challenger if improve else incumbent)(c, end - 2)
    print(
        json.dumps(
            dict(
                monitor=monitor,
                proposal=suggestion["window"],
                incumbent=old,
                candidate=new,
                chosen="candidate" if improve else "incumbent",
                holdout=final,
                benchmark=float(np.prod(1 + realised[c : end - 2, -1]) - 1),
                promotion=False,
            ),
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    from uuid import uuid4

    with rooms.activate(rooms.Room(uuid4().hex, "CN")):
        run(sys.stdin.buffer.read())
