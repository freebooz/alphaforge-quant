"""Additional causal inputs and optional sequence expert for versioned V5 trials."""

from __future__ import annotations

import numpy as np
import torch
from torch import nn
from scipy.special import expit
from scipy.stats import rankdata
from .outcomes import ROUND_TRIP
from .data import HORIZON


def multiscale(panel, names, x, active):
    close = panel["close"]
    gross = (close + panel["dividend"]) * panel["split"] / close.shift(1)
    wealth = gross.fillna(1).cumprod()
    extra = {}
    # Only completed periods enter today's tensor, even on a partial final week.
    for key, freq in (("week", "W-FRI"), ("month", "M")):
        group = wealth.index.to_period(freq)
        table = wealth.groupby(group, sort=True).last()
        observed = table.pct_change(fill_method=None).shift(1).reindex(group)
        extra["prior_" + key] = observed.iloc[:, :-1].to_numpy()
    r = gross.iloc[:, :-1] - 1
    market = gross.iloc[:, -1] - 1
    extra["beta_60"] = (
        r.rolling(60)
        .cov(market)
        .div(market.rolling(60).var().clip(lower=1e-10), axis=0)
        .to_numpy()
    )
    extra["relative_20"] = (
        x[..., names.index("return_20")] - x[..., names.index("market_return")]
    )
    # Peer observations come strictly from the membership known at the decision.
    for col in ("return_5", "vol_20", "dollar_volume"):
        value = x[..., names.index(col)]
        mask = active & np.isfinite(value)
        ranks = rankdata(np.where(mask, value, np.nan), nan_policy="omit", axis=1)
        extra["universe_" + col] = np.where(
            mask, (ranks - 0.5) / mask.sum(1, keepdims=True).clip(min=1), 0.5
        )
    return [*names, *extra], np.concatenate(
        (x, np.stack(list(extra.values()), -1).astype("float32")), axis=-1
    )


class Sequence(nn.Module):
    """All encoders see trailing windows only. Output heads match the shared TCN loss."""

    def __init__(self, features, kind, width, window):
        super().__init__()
        self.kind = kind
        self.embed = nn.Linear(features, width)
        self.head = nn.Sequential(
            nn.LayerNorm(width), nn.Dropout(0.15), nn.Linear(width, 4)
        )
        if kind in ("gru", "rnn", "lstm", "attention_lstm", "cnn_lstm"):
            self.recurrent = {"gru": nn.GRU, "rnn": nn.RNN}.get(kind, nn.LSTM)(
                width, width, batch_first=True
            )
        if kind == "attention_lstm":
            self.attention = nn.Linear(width, 1)
        if kind in ("cnn", "cnn_lstm"):
            self.convolution = nn.Sequential(
                nn.ConstantPad1d((2, 0), 0), nn.Conv1d(width, width, 3), nn.GELU()
            )
        if kind in ("transformer", "patch"):
            if kind == "patch":
                self.patch = nn.Conv1d(width, width, 5, stride=5)
            self.position = nn.Parameter(torch.randn(1, window, width) * 0.01)
            self.layer = nn.TransformerEncoderLayer(
                width, 4, 2 * width, dropout=0.15, batch_first=True
            )
        if kind == "mlp":
            self.dense = nn.Sequential(nn.Linear(2 * width, width), nn.GELU())

    def forward(self, x):
        z = self.embed(x)
        if hasattr(self, "convolution"):
            z = self.convolution(z.transpose(1, 2)).transpose(1, 2)
        if hasattr(self, "recurrent"):
            z = self.recurrent(z)[0]
        if hasattr(self, "attention"):
            return self.head((z * self.attention(z).softmax(1)).sum(1))
        if hasattr(self, "patch"):
            z = self.patch(z[:, -(z.size(1) // 5 * 5) :].transpose(1, 2)).transpose(
                1, 2
            )
        if hasattr(self, "layer"):
            z = self.layer(z + self.position[:, : z.size(1)])
        if hasattr(self, "dense"):
            return self.head(self.dense(torch.cat((z[:, -1], z.mean(1)), dim=1)))
        return self.head(z[:, -1])


def train_expert(
    model, x, y, train, val, epochs, seed, check, active, plan, resume, incremental
):
    from .models import Forecast
    from .checkpoints import EpochCheckpoint

    count = int(active[train].sum())
    width = 16 if count < 8000 else 32
    # A small bounded search. Architecture selection sees validation only.
    kinds = [plan["network"]]
    if incremental and getattr(model, "expert", None):
        kinds = [model.sequence["kind"]]
        width = model.sequence["width"]
    elif kinds == ["auto"]:
        kinds = ["gru", "cnn"] if count < 12000 else ["gru", "patch"]
    trials = []
    best = None
    for k, kind in enumerate(kinds):
        check()
        torch.manual_seed(seed + 100 + k)
        m = Forecast(model.names, model.avg, model.sd)
        m.window = model.window
        m.net = Sequence(len(model.names), kind, width, m.window)
        if incremental and getattr(model, "expert", None):
            m.net.load_state_dict(model.expert.state_dict())
        m.telemetry = lambda row: model.telemetry(
            {**row, "network": kind}
        )
        if resume:
            checkpoint = model.checkpoint
            m.checkpoint = EpochCheckpoint(
                checkpoint.path.with_suffix("." + kind + ".pt"),
                dict(parent=checkpoint.key, network=kind, width=width),
            )
        m.train_tcn(x, y, train, val, epochs, seed + 100 + k, check, active)
        value = float(np.mean(m.history[m.best_epoch - 1]["validation"]))
        trial = dict(
            kind=kind,
            width=width,
            loss=value,
            epochs=m.history,
            best_epoch=m.best_epoch,
            resumed_epochs=m.resumed_epochs,
            parameters=sum(p.numel() for p in m.net.parameters()),
            resources=m.resources,
        )
        trials.append(trial)
        if best is None or value < best[0]:
            best = value, trial, m.net
    model.expert = best[2]
    model.sequence = {**best[1], "trials": trials}


def regime(x, names):
    return np.where(
        x[..., names.index("market_vol")] >= 0.02,
        2,
        np.where(x[..., names.index("market_return")] >= 0, 1, 0),
    )


def calibrate_mix(p, truth, days):
    """Overlapping forward labels on one short tape cannot identify a new base rate."""
    from .models import guarded_calibration

    fitted, audit = guarded_calibration(np.log(p / (1 - p)), truth)
    audit["distinct_sessions"] = int(days)
    proposed = expit(fitted[0] * np.log(p / (1 - p)) + fitted[1])
    if days < 2 * HORIZON or (
        np.any(p > 0.5) and np.any(p <= 0.5)
        and (np.all(proposed > 0.5) or np.all(proposed <= 0.5))
    ):
        audit.update(rejected=True, reason="short_window" if days < 2 * HORIZON else "collapsed")
        return [1.0, 0.0, False], audit
    return fitted, audit


def train_mix(model, x, y, cal, active, plan):
    """Score frozen experts on one block, purge the label overlap, calibrate on another."""
    n = plan["blend_days"]
    if len(cal) < n + 10:
        raise ValueError("组合时间隔离区间不足")
    a = cal[:n]
    tail = cal[cal > a[-1] + plan["purge"]]
    if len(a) < n or len(tail) < 10:
        raise ValueError("组合时间隔离区间不足")
    model.mixture = None
    # Obtain uncalibrated probabilities. Do not fit on component calibrators' training outputs.
    pred = model.predict(x, cal, model.names, active=active)
    probs, returns = components(pred)
    region = regime(x[cal], model.names)
    use = active[cal]
    truth = y[cal].astype(float)
    score = np.square(probs - (truth > 0)[..., None]) + np.abs(
        returns - truth[..., None]
    )
    prefix = use & (cal[:, None] <= a[-1])

    def weights(mask):
        loss = score[mask].mean(0)
        raw = 1 / np.maximum(loss, 1e-5)
        return 0.5 / len(raw) + 0.5 * raw / raw.sum()

    base = weights(prefix)
    by_region = []
    for i in range(3):
        mask = prefix & (region == i)
        days = int(mask.any(1).sum())
        w = (
            (0.5 * base + 0.5 * weights(mask))
            if days >= plan["min_regime_days"]
            else base
        )
        by_region.append(dict(days=days, weights=w.tolist()))
    w = np.array([r["weights"] for r in by_region])[region]
    # Rank penalties in return units. Choose on the weight block only, never on
    # the final calibrator or trading period. Compare against an unpenalized fit.
    from .competition import series_ic, avg

    expected = (returns * w).sum(-1)
    risk = x[cal, :, model.names.index("vol_20")] * np.sqrt(20)
    uncertainty = returns.std(-1)
    penalties = []
    for lam, gamma in ((0, 0), (0.25, 0.5), (0.5, 1), (0.75, 1)):
        score = expected - lam * risk - gamma * uncertainty
        quality = avg(series_ic(score, truth, prefix, rank=True))
        penalties.append(dict(risk=lam, dispersion=gamma, rank_ic=quality))
    chosen = max(
        penalties, key=lambda v: v["rank_ic"] if v["rank_ic"] is not None else -2
    )
    mask = use & (cal[:, None] >= tail[0])
    p = np.sum(probs * w, axis=-1)[mask].clip(1e-7, 1 - 1e-7)
    model.blend, audit = calibrate_mix(p, truth[mask], mask.any(axis=1).sum())
    model.calibration_audit["blend"] = audit
    model.mixture = dict(
        experts=plan["experts"],
        ranking="net_return_rank_v1",
        base=base.tolist(),
        regions=by_region,
        penalty=chosen,
        penalty_search=penalties,
        weight_end=int(a[-1]),
        last_weight_label=int(a[-1] + plan["purge"]),
        calibration_start=int(tail[0]),
        calibration_end=int(tail[-1]),
        weight_samples=int(prefix.sum()),
        calibration_samples=int(mask.sum()),
    )


def components(out):
    return (
        np.stack(
            [
                out[k]
                for k in (
                    "linear_probability",
                    "lightgbm_probability",
                    "raw_probability",
                    "sequence_probability",
                )
            ],
            -1,
        ),
        np.stack(
            [
                out[k]
                for k in ("linear", "lightgbm_return", "tcn_return", "sequence_return")
            ],
            -1,
        ),
    )


def blend(model, x, out, ranks, active):
    probs, returns = components(out)
    reg = regime(x, model.names)
    weights = np.array([v["weights"] for v in model.mixture["regions"]])[reg]
    for i, name in enumerate(model.mixture["experts"]):
        out["weight_" + name] = weights[..., i]
    p = (probs * weights).sum(-1).clip(1e-7, 1 - 1e-7)
    out.update(
        blend_raw=p,
        probability=expit(model.blend[0] * np.log(p / (1 - p)) + model.blend[1]),
        expected_return=(returns * weights).sum(-1),
        disagreement=probs.std(-1),
        return_dispersion=returns.std(-1),
        regime_id=reg,
    )
    ranks_by_model = np.stack(
        [ranks(out[k]) for k in ("linear", "lightgbm", "tcn", "sequence")], -1
    )
    out["ensemble"] = (ranks_by_model * weights).sum(-1) / active.sum(
        1, keepdims=True
    ).clip(min=1)
    if "h20_state" in out:
        out["h20_state"] = np.where(out["disagreement"] > 0.20, 7, out["h20_state"])
        out["h20_state"] = np.where(
            (out["h20_state"] == 0) & (out["expected_return"] <= ROUND_TRIP),
            6,
            out["h20_state"],
        )
        out["opportunity"] = (
            out["expected_return"]
            - ROUND_TRIP
            - out["return_dispersion"]
            - 0.25 * out["h20_drawdown"]
        )
        if "penalty" in model.mixture:
            params = model.mixture["penalty"]
            risk = x[..., model.names.index("vol_20")] * np.sqrt(20)
            out["opportunity"] = (
                out["expected_return"]
                - ROUND_TRIP
                - params["risk"] * risk
                - params["dispersion"] * out["return_dispersion"]
            )
        out["ensemble"] = 0.75 * out["ensemble"] + 0.25 * ranks(
            out["opportunity"]
        ) / active.sum(1, keepdims=True).clip(min=1)
        if model.mixture.get("ranking") == "net_return_rank_v1":
            # Match the expected P&L used by the order cost check. Keep the
            # independent rank heads as a secondary signal, never waive a veto.
            net = out["expected_return"] - ROUND_TRIP
            score = ranks(net) / active.sum(1, keepdims=True).clip(min=1)
            out["ensemble"] = (2 * score + out["ensemble"]) / 3
