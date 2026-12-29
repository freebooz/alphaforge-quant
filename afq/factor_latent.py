"""Frozen, training-only bottleneck. Inference is a stored matrix transform."""

import json
import numpy as np
from .data import digest
from .factor_engine import ENGINE


def infer(x, card):
    valid = np.isfinite(x).all(-1)
    norm = (x - card["mean"]) / card["std"]
    code = np.tanh(norm.clip(-6, 6) @ np.asarray(card["encoder"]).T + card["bias"])
    code[~valid] = np.nan
    return code


def discover(definitions, read, active, split, meta, seed):
    import torch
    from torch import nn

    refs = [
        d
        for d in definitions
        if d["source"] == "预置"
        and d["expr"]
        in (
            "pct(tr,5)",
            "pct(tr,20)",
            "pct(tr,60)",
            "std(ret,20)",
            "tr/mean(tr,20)-1",
            "volume/mean(volume,20)",
            "pct(tr,20)-pct(market,20)",
            "mean(range_pct,14)",
        )
    ]
    if len(refs) < 4:
        return {}, []
    x = np.stack([read(d) for d in refs], axis=2)
    fit = x[:split][active[:split] & np.isfinite(x[:split]).all(2)]
    if len(fit) < 500:
        return {}, []
    mu, sd = fit.mean(0), fit.std(0).clip(min=1e-8)
    batch = torch.tensor(((fit - mu) / sd).clip(-6, 6), dtype=torch.float32)
    with torch.random.fork_rng(devices=[]):
        torch.random.default_generator.manual_seed(seed)
        model = nn.Sequential(
            nn.Linear(len(refs), 3), nn.Tanh(), nn.Linear(3, len(refs))
        )
        opt = torch.optim.Adam(model.parameters(), lr=0.04)
        for _ in range(32):
            opt.zero_grad()
            loss = nn.functional.mse_loss(model(batch), batch)
            loss.backward()
            opt.step()
    card = dict(
        version=ENGINE,
        model="tanh-autoencoder-v1",
        epochs=32,
        seed=seed,
        train_rows=len(fit),
        end_exclusive=split,
        sha=meta["sha256"],
        inputs=[d["id"] for d in refs],
        mean=mu.tolist(),
        std=sd.tolist(),
        encoder=model[0].weight.detach().tolist(),
        bias=model[0].bias.detach().tolist(),
        clip=6.0,
    )
    fingerprint = digest(json.dumps(card, sort_keys=True).encode())
    hidden = infer(x, card)
    out = []
    for j in range(3):
        key = fingerprint + "." + str(j)
        out.append(
            dict(
                id=digest(key.encode())[:20],
                name=f"隐式特征 {j + 1}",
                category="隐式特征",
                expr="tanh · " + fingerprint[:12] + " / " + str(j + 1),
                canonical=key,
                model=card,
                fields=sorted(set.union(*(set(r["fields"]) for r in refs))),
                parents=card["inputs"],
                window=max(d["window"] for d in refs),
                recursive=False,
                source="自编码器",
            )
        )
    return {d["id"]: hidden[:, :, j] for j, d in enumerate(out)}, out
