"""A single, fixed challenger following a failed direction experiment. Exploration only."""

from pathlib import Path
import argparse
import numpy as np
import pandas as pd
from scipy.spatial.distance import cdist

from . import jobs, trials
from .data import HORIZON, features, reopen, save, load, digest, utc
from .competition import evaluate
from .outcomes import horizon_targets
from .policy import TARGET
from .research import replay
from .validation import eligibility

COLUMNS = [
    "return_5",
    "return_20",
    "return_60",
    "vol_20",
    "market_return",
    "market_vol",
    "breadth",
    "channel",
    "downside",
]
SPEC = dict(
    version="conditional-v1",
    neighbors=24,
    columns=COLUMNS,
    prior=[1, 1],
    horizon=HORIZON,
    threshold=0.5,
    benchmark="SPY",
    ranking="mean_excess",
    historical_independent=False,
    promotion_allowed=False,
)


def specification():
    from . import rooms
    return dict(SPEC, benchmark=rooms.current.get().benchmark)


def predict(x, absolute, excess, active, ids):
    """Fit on spaced, mature decisions. Do not count overlapping labels as new dates."""
    from .models import split

    train, _, _ = split(int(ids[0]))
    days = train[::-HORIZON]
    days = days[active[days].any(axis=1)]
    if not len(days) or days.max() + HORIZON >= ids[0]:
        raise ValueError("近邻法没有安全的训练边界")
    eligible = active[days]
    values = x[days][eligible].astype(float)
    n = min(len(values), SPEC["neighbors"])
    if n < 3:
        raise ValueError("近邻历史样本不足")
    outcome = np.column_stack([a[days][eligible] for a in (absolute, excess)])
    mean, sd = values.mean(0), values.std(0).clip(min=1e-8)
    z = (values - mean) / sd
    queries = (x[ids].reshape(-1, x.shape[-1]) - mean) / sd
    parts = []
    for chunk in np.array_split(queries, max(1, (len(queries) + 127) // 128)):
        # Stable sort defines a deterministic tie-break on input order.
        chosen = np.argsort(cdist(chunk, z, "sqeuclidean"), axis=1, kind="stable")[
            :, :n
        ]
        obs = outcome[chosen]
        parts.append(
            np.column_stack(((1 + (obs > 0).sum(axis=1)) / (n + 2), obs.mean(axis=1)))
        )
    estimates = np.concatenate(parts).reshape(len(ids), x.shape[1], 4)
    card = dict(
        days=days.tolist(),
        mean=mean.tolist(),
        sd=sd.tolist(),
        neighbors=n,
        last_label=int(days.max() + HORIZON),
        decision=int(ids[0]),
        samples=len(values),
        training_sha256=digest(values.tobytes() + outcome.tobytes()),
    )
    return estimates, card


def experiment(panel, x, y, names, active, check=lambda: None):
    excess = horizon_targets(panel, active)[HORIZON]["excess"]
    data = x[..., [names.index(k) for k in COLUMNS]]
    output = np.full((*y.shape, 4), np.nan)
    first, end = len(y) - 882, len(y) - 126
    folds = []

    def stats(a, b):
        idx = slice(a, b - HORIZON)
        p, q, m, r = output[idx].transpose(2, 0, 1)
        return dict(
            absolute=evaluate(p, m, r, y[idx], active[idx]),
            relative=evaluate(q, r, r, excess[idx], active[idx]),
        )

    for a in (first, first + 252, first + 504, end):
        check()
        b = min(a + 252, len(y))
        ids = np.arange(a, b)
        output[ids], card = predict(data, y, excess, active, ids)
        folds.append(dict(card, **stats(a, b)))
    periods = {}
    ledgers = {}
    preds = {"conditional": output[..., 3]}
    for name, a, b in (("backtest", first, end), ("paper", end, len(y))):
        record = stats(a, b)
        ledgers[name] = {}
        for method in ("conditional", "equal"):
            check()
            book = replay(panel, preds, a, b - 1, method, target=TARGET)
            ledgers[name][method] = book
            record[method] = dict(**book["metrics"], frozen=book["frozen"])
        periods[name] = record
    diag = periods["backtest"]["absolute"]
    failures = []
    if any(f["absolute"]["degenerate"] for f in folds):
        failures.append("至少一折方向退化")
    if (
        diag["auc"] is None
        or diag["auc"] <= 0.5
        or diag["mcc"] <= 0
        or diag["accuracy"] <= max(diag["up_share"], 1 - diag["up_share"])
    ):
        failures.append("绝对方向未通过原始基线")
    for name, r in periods.items():
        if any(
            r[k]["frozen"] or not r[k]["trades"] for k in ("conditional", "equal")
        ) or r["conditional"]["net_return"] <= max(0, r["equal"]["net_return"]):
            failures.append(name + " 风险或净收益未通过")
    results = dict(
        **periods,
        folds=folds,
        blockers=failures + ["已见区间探索，不具备独立验证资格"],
        state="rejected" if failures else "research",
        auto_promoted=False,
        prediction_sha256=digest(output[first:].tobytes()),
        spec=specification(),
    )
    return results, output[first:], ledgers


def registered(protocol, gate):
    trial = protocol.get("trial") or {}
    variant = trial.get("spec", {}).get("followup")
    if variant is not None and variant != specification():
        raise ValueError("受控研究假设未按预登记冻结")
    return bool(
        variant and gate["status"] == "rejected" and not trial.get("exploratory")
    )


def automatic(out, panel, x, y, names, active, check=lambda: None, *, verify=False):
    results, pred, books = experiment(panel, x, y, names, active, check)
    dates = panel["close"].index[-882:]
    symbols = panel["close"].columns[:-1]
    df = pd.DataFrame(
        pred.reshape(-1, 4),
        columns=["probability", "outperform", "return", "excess"],
        index=pd.MultiIndex.from_product(
            [dates, symbols], names=["decision", "symbol"]
        ),
    )
    df["eligible"] = active[-882:].ravel()
    path = out / "conditional.parquet"
    if verify:
        pd.testing.assert_frame_equal(
            df.reset_index(), pd.read_parquet(path), check_exact=True
        )
        if load(out / "conditional-ledger.json") != books:
            raise ValueError("条件分布备选策略复算不一致")
    else:
        df.reset_index().to_parquet(path, index=False)
        save(out / "conditional-ledger.json", books)
    return results


def followup(run, verify=False):
    parent = jobs.sealed_report(run)
    if "followup" in parent.get("competition", {}):
        raise ValueError("本轮已有封存的条件分布研究，请用 afq.recheck 复核")
    if parent["gate"]["status"] != "rejected" or "competition" not in parent:
        raise ValueError("仅复核已拒绝的新版比较")
    meta = parent["snapshot"]
    if trials.protected(meta["start"], meta["end"]):
        raise ValueError("研究输入与未封存影子窗口重叠")
    root = jobs.data_root() / "challengers" / run / SPEC["version"]
    if not verify:
        root.mkdir(parents=True, exist_ok=False)
        save(
            root / "protocol.json",
            dict(
                parent=run,
                created=utc(),
                snapshot=meta["snapshot"],
                source=digest(Path(__file__).read_bytes()),
                spec=specification(),
            ),
        )
    protocol = load(root / "protocol.json")
    if (
        protocol["spec"] != specification()
        or protocol["parent"] != run
        or protocol["snapshot"] != meta["snapshot"]
    ):
        raise ValueError("挑战者协议变更")
    raw, _ = reopen(jobs.data_root(), meta["snapshot"])
    panel, names, x, y = features(raw)
    active = eligibility(panel)
    report, pred, books = experiment(panel, x, y, names, active)
    path = root / "predictions.parquet"
    if verify:
        hashes = load(root / "checksums.json")
        if set(hashes) != {
            "protocol.json",
            "results.json",
            "ledger.json",
            "predictions.parquet",
        } or any(digest((root / k).read_bytes()) != v for k, v in hashes.items()):
            raise ValueError("挑战者产物变更")
        if report != load(root / "results.json") or books != load(root / "ledger.json"):
            raise ValueError("挑战者复算失败")
        values = pd.read_parquet(path)
        np.testing.assert_array_equal(
            values[["probability", "outperform", "return", "excess"]].to_numpy(),
            pred.reshape(-1, 4),
        )
    else:
        dates = panel["close"].index[-882:]
        symbols = panel["close"].columns[:-1]
        df = pd.DataFrame(
            pred.reshape(-1, 4),
            columns=["probability", "outperform", "return", "excess"],
            index=pd.MultiIndex.from_product(
                [dates, symbols], names=["decision", "symbol"]
            ),
        )
        df["eligible"] = active[-882:].ravel()
        df.reset_index().to_parquet(path, index=False)
        save(root / "results.json", report)
        save(root / "ledger.json", books)
        save(
            root / "checksums.json",
            {p.name: digest(p.read_bytes()) for p in root.iterdir()},
        )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    result = followup(args.run, args.verify)
    print(args.run, result["state"], result["blockers"], result["prediction_sha256"])
