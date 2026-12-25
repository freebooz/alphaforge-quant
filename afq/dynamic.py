"""Offline expanding-window dynamic universe study. No registry or account writes."""

from __future__ import annotations

import argparse
from datetime import date
import io
import json
from pathlib import Path
import platform
import sys
import time

import numpy as np
import pandas as pd
from scipy.special import expit
from .competition import evaluate, RULES
from .outcomes import logistic

from . import jobs, trials
from .data import HORIZON, atomic, digest, load, save, utc
from .dynamic_data import (
    FEATURES,
    RETURN_ZERO_ATOL,
    archive,
    audit_archive,
    samples,
    write_masks,
)
from .dynamic_ledger import replay
from .history import checksum
from .policy import ADV, CAPITAL, COST_BP, FEE, FREEZE, GROSS, SINGLE, TARGET, TOP_K

SIZES = (30, 50, 100, 300, 500, None)
VERSION = "dynamic-us-v3"
PENALTY = 0.01


def read_summary(folder: Path):
    path = folder / "summary.json"
    if not path.is_file():
        return dict(available=False, pools=[])
    raw = path.read_bytes()
    seal = folder / "summary.sha256"
    if not seal.is_file() or digest(raw) != seal.read_text(encoding="ascii").strip():
        raise ValueError("动态实验摘要未通过校验")
    data = json.loads(raw)
    if (
        data["protocol"] not in ("dynamic-us-v1", "dynamic-us-v2", VERSION)
        or data["market"] != "XNYS"
        or data["historical_independent"] is not False
        or data["forward_eligible"] is not False
        or [s["size"] for s in data["pools"]] != [str(s or "all") for s in SIZES]
    ):
        raise ValueError("缺少完整、隔离的动态实验")
    return data


def _published(root: Path):
    # A new study is visible only after its final atomic seal. Never replace a prior run.
    current = root / VERSION
    if (current / "summary.sha256").is_file():
        return current
    return root / "dynamic"


def summary(root: Path):
    return read_summary(_published(root))


def day_asof(root: Path, day: str, as_of: str, size: int | None = None):
    """Historical end-of-day view. Do not disclose later membership or label coverage."""
    folder = _published(root)
    info = read_summary(folder)
    if (
        not info["available"]
        or size not in SIZES
        or not info["source_start"] <= day <= as_of <= info["source_end"]
        or date.fromisoformat(day).isoformat() != day
        or date.fromisoformat(as_of).isoformat() != as_of
    ):
        raise ValueError("日期、截止日或股票池版本无效")
    manifest = (folder / "checksums.json").read_bytes()
    masks = (folder / "masks.parquet").read_bytes()
    if (
        digest(manifest) != info["artifacts_sha256"]
        or digest(masks) != json.loads(manifest)["masks.parquet"]
    ):
        raise ValueError("动态股票池掩码完整性不符")
    rows = pd.read_parquet(
        io.BytesIO(masks), filters=[("date", "=", pd.Timestamp(day))]
    )
    if rows.empty or rows.symbol.duplicated().any():
        raise ValueError("所选交易日无有效记录")
    rows = rows.loc[rows.member].copy()
    allowed = rows.predict & (rows.liquidity_rank <= (size or len(rows)))
    due = rows.ready_day.notna() & (rows.ready_day <= pd.Timestamp(as_of))
    rows["predict"] = rows["can_buy"] = allowed
    rows["train"] = allowed & due & rows.label_observed
    rows["label_observed"] = rows.label_observed.where(due)
    rows["ready_day"] = rows.ready_day.where(due).dt.strftime("%Y-%m-%d")
    return dict(
        market="XNYS",
        snapshot=info["snapshot"],
        day=day,
        as_of=as_of,
        size=str(size or "all"),
        members=len(rows),
        eligible=int(allowed.sum()),
        trainable=int(rows.train.sum()),
        forward_eligible=False,
        rows=json.loads(rows.drop(columns="date").to_json(orient="records")),
    )


def _peak_mb():
    if sys.platform == "win32":
        import ctypes as ct
        from ctypes import wintypes

        class Counters(ct.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("page_faults", wintypes.DWORD),
                ("peak_working_set", ct.c_size_t),
                ("remaining", ct.c_size_t * 7),
            ]

        stats = Counters()
        stats.cb = ct.sizeof(stats)
        fn = ct.windll.psapi.GetProcessMemoryInfo
        if fn(ct.c_void_p(-1), ct.byref(stats), stats.cb):
            return round(stats.peak_working_set / 1024**2, 1)
        return None
    import resource

    return round(
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        / (1024**2 if sys.platform == "darwin" else 1024),
        1,
    )


def fit(m, active, cutoff):
    """Train only on labels that mature strictly before the prediction window."""
    if cutoff <= HORIZON:
        raise ValueError("历史日期不足")
    stop = cutoff - HORIZON
    mask = active[:stop] & np.isfinite(m.y[:stop])
    y = m.y[:stop][mask]
    if not len(y) or not (y.min() <= 0 < y.max()):
        raise ValueError("成熟样本不足或缺少方向类别")
    x = m.x[:stop][mask].astype(float)
    mean, sd = x.mean(0), np.maximum(x.std(0), 1e-8)
    x = np.clip((x - mean) / sd, -8, 8)
    n = len(x)
    gram = (x.T @ x) / n + PENALTY * np.eye(x.shape[1])
    ridge = np.linalg.solve(gram, x.T @ (y - y.mean()) / n)
    coefficients = logistic(np.column_stack((np.ones(n), x)), y)
    return dict(
        samples=n,
        first=int(np.flatnonzero(mask.any(axis=1))[0]),
        last=int(np.flatnonzero(mask.any(axis=1))[-1]),
        mean=mean.tolist(),
        sd=sd.tolist(),
        ridge=ridge.tolist(),
        intercept=float(y.mean()),
        logistic=coefficients[1:] + coefficients[:1],
        penalty=PENALTY,
        fit_share=float((y > 0).mean()),
    )


def predict(model, x):
    data = np.clip((x.astype(float) - model["mean"]) / model["sd"], -8, 8)
    score = data @ model["ridge"] + model["intercept"]
    probability = expit(data @ model["logistic"][:-1] + model["logistic"][-1])
    return score, probability


def diagnostics(scores, prob, y, active):
    # All predictions are counted even if a missing path censors the later outcome.
    a = active & np.isfinite(y)
    if not a.any() or not np.isfinite(prob[active]).all():
        raise ValueError("缺少有效的样本外预测或标签")
    metrics = evaluate(prob, scores, scores, y, a)
    share = metrics["up_share"]
    naive = max(share, 1 - share)
    near_single = (
        min(metrics["predicted_up_share"], 1 - metrics["predicted_up_share"])
        < RULES["min_class_share"]
    )
    return dict(
        predictions=int(active.sum()),
        actuals=int(a.sum()),
        auc=metrics["auc"],
        up_share=float((prob[active] > 0.5).mean()),
        actual_up=share,
        accuracy=metrics["accuracy"],
        rank_ic=metrics["rank_ic"],
        prob_sd=metrics["probability_std"],
        metrics=metrics,
        majority=naive,
        direction_ok=bool(
            not metrics["degenerate"]
            and not near_single
            and metrics["accuracy"] > naive
            and (metrics["auc"] or 0) > 0.5
            and metrics["mcc"] > 0
        ),
        near_single=near_single,
        degenerate=bool(metrics["degenerate"] or near_single),
    )


def _book(p, m, a, b, active, score, folder, phase):
    result = {}
    for name, prediction in [("ridge", score), ("equal", None)]:
        book = replay(p, m, a, b, active, prediction)
        if book != replay(p, m, a, b, active, prediction):
            raise ValueError("独立初值回放结果不一致")
        save(folder / f"{phase}-{name}.json", book)
        result[name] = {
            k: book[k]
            for k in (
                "net_return",
                "max_drawdown",
                "blocked",
                "frozen",
                "trades",
                "cash_cents",
                "receivable_cents",
                "fees_cents",
            )
        }
        result[name].update(
            days=len(book["dates"]), outside_days=len(book["held_outside_pool"])
        )
    return result


def study(p, m, size, folder):
    before = time.perf_counter()
    folder.mkdir(exist_ok=False)
    active = m.pool(size)
    scores = np.full_like(m.y, np.nan)
    probability = np.full_like(m.y, np.nan)
    n = len(p.dates)
    first, final = n - 882, n - 126
    if first < 251:
        raise ValueError("预登记动态实验样本不足")
    folds = []
    for k, start in enumerate((first, first + 252, first + 504, final)):
        end = min(n, start + 252)
        model = fit(m, active, start)
        model.update(
            train_start=str(p.dates[model["first"]].date()),
            train_end=str(p.dates[model["last"]].date()),
            last_label=str(p.dates[model["last"] + HORIZON].date()),
            first_test=str(p.dates[start].date()),
            last_test=str(p.dates[end - 1].date()),
            features=FEATURES,
        )
        test = slice(start, end)
        x = m.x[test][active[test]]
        score, pr = predict(model, x)
        path = folder / f"fold-{k + 1}.json"
        save(path, model)
        check = predict(load(path), x)
        np.testing.assert_array_equal(check[0], score)
        np.testing.assert_array_equal(check[1], pr)
        scores[test][active[test]] = score
        probability[test][active[test]] = pr
        stable = slice(start, end - HORIZON)
        folds.append(
            dict(
                start=model["first_test"],
                end=model["last_test"],
                train_samples=model["samples"],
                last_label=model["last_label"],
                **diagnostics(
                    scores[stable], probability[stable], m.y[stable], active[stable]
                ),
            )
        )
    oos = slice(first, final)
    mask = active[oos]
    i, j = np.nonzero(active[first:])
    i += first
    pd.DataFrame(
        dict(
            date=p.dates.take(i),
            ticker=pd.Index(p.symbols).take(j),
            probability=probability[i, j],
            expected_return=scores[i, j],
            outcome=m.y[i, j],
            fold=np.minimum((i - first) // 252 + 1, 4),
        )
    ).to_parquet(folder / "predictions.parquet", index=False)
    y = m.y[oos].copy()
    y[-HORIZON:] = np.nan
    diagnostics_all = diagnostics(scores[oos], probability[oos], y, mask)
    diagnostics_all["degenerate"] |= any(f["degenerate"] for f in folds)
    diagnostics_all["direction_ok"] &= all(f["direction_ok"] for f in folds)
    base = _book(p, m, first, final, active, scores, folder, "backtest")
    paper = _book(p, m, final, n, active, scores, folder, "paper")
    blocked = "；".join(f"{k} {v['blocked']}" for k, v in base.items() if v["blocked"])
    result = dict(
        size=str(size or "all"),
        min_pool=int(mask.sum(axis=1).min()),
        max_pool=int(mask.sum(axis=1).max()),
        unique_symbols=int(mask.any(axis=0).sum()),
        train_samples=folds[0]["train_samples"],
        folds=folds,
        missing_paths=int((mask[:-HORIZON] & ~np.isfinite(y[:-HORIZON])).sum()),
        not_yet_due=int(mask[-HORIZON:].sum()),
        **diagnostics_all,
        net_return=base["ridge"]["net_return"],
        max_drawdown=base["ridge"]["max_drawdown"],
        equal_return=base["equal"]["net_return"],
        blocked=blocked,
        backtest=base,
        paper=paper,
        replay_match=True,
        peak_mb=_peak_mb(),
        seconds=round(time.perf_counter() - before, 3),
        admitted=False,
    )
    save(folder / "result.json", result)
    return result


def run(output: Path):
    start = time.perf_counter()
    jobs.check_mode()
    meta = load(jobs.ROOT / "history" / "latest.json")
    if trials.protected(meta["requested_start"], meta["requested_end"]):
        raise ValueError("保护中的独立影子日期不可用于训练")
    output.mkdir(parents=True, exist_ok=False)
    spec = dict(
        protocol=VERSION,
        market="XNYS",
        snapshot=meta["snapshot"],
        registered=utc(),
        sizes=[str(k or "all") for k in SIZES],
        historical_independent=False,
        forward_eligible=False,
        source=meta["sources"],
        horizon=HORIZON,
        return_zero_atol=RETURN_ZERO_ATOL,
        features=FEATURES,
        seed=None,
        penalty=PENALTY,
        diagnostics={
            k: RULES[k]
            for k in (
                "min_probability_std",
                "min_class_share",
                "max_ece",
                "min_sample",
                "minimum_rank_days",
                "calibration_bins",
            )
        },
        pool="D0 ADV in dollars descending, ticker ascending",
        split="expanding 3 x 252 then 126 replay, 20 day purge",
        cost_bp=COST_BP,
        fee_cents=FEE,
        single_cap=SINGLE,
        gross_cap=GROSS,
        capital_cents=CAPITAL,
        adv_cap=ADV,
        freeze=FREEZE,
        target=TARGET,
        top_k=TOP_K,
        python=platform.python_version(),
        numpy=np.__version__,
        pandas=pd.__version__,
        code={
            path.name: checksum(path)
            for path in (
                *Path(__file__).parent.glob("dynamic*.py"),
                Path(__file__).with_name("execution.py"),
                Path(__file__).with_name("competition.py"),
                Path(__file__).with_name("outcomes.py"),
                Path(__file__).with_name("policy.py"),
            )
        },
    )
    save(output / "protocol.json", spec)
    try:
        p = archive(jobs.ROOT, meta)
        long_audit = audit_archive(jobs.ROOT, meta)
        save(output / "archive-audit.json", long_audit)
        m = samples(p)
        write_masks(output / "masks.parquet", p, m)
        totals = dict(
            sessions=len(p.dates),
            codes=len(p.symbols),
            member_days=int(p.member.sum()),
            missing=int((p.member & ~p.observed).sum()),
            halts=int((p.member & p.halted).sum()),
            valid=int((p.member & m.valid).sum()),
            warm=int(m.pool().sum()),
            unsupported=int((p.member & p.observed & ~np.isfinite(p.opening)).sum()),
            invalid_actions=int(
                (p.member & np.isfinite(p.split) & (p.split != np.trunc(p.split))).sum()
            ),
        )
        seconds = round(time.perf_counter() - start, 3)
        print("masks", totals, seconds, "seconds", flush=True)
        pools = []
        for size in SIZES:
            label = str(size or "all")
            result = study(p, m, size, output / label)
            pools.append(result)
            print(
                label,
                result["seconds"],
                result["peak_mb"],
                result["blocked"],
                flush=True,
            )
        manifest = {
            path.relative_to(output).as_posix(): checksum(path)
            for path in sorted(output.rglob("*"))
            if path.is_file()
        }
        save(output / "checksums.json", manifest)
        save(
            output / "summary.json",
            dict(
                protocol=VERSION,
                available=True,
                snapshot=meta["snapshot"],
                market="XNYS",
                start=str(p.dates[-882].date()),
                end=str(p.dates[-127].date()),
                source_start=str(p.dates[0].date()),
                source_end=str(p.dates[-1].date()),
                historical_independent=False,
                forward_eligible=False,
                pools=pools,
                coverage=totals,
                archive=long_audit,
                prepared_seconds=seconds,
                seconds=round(time.perf_counter() - start, 3),
                artifacts_sha256=checksum(output / "checksums.json"),
                created=utc(),
            ),
        )
        atomic(
            output / "summary.sha256", checksum(output / "summary.json").encode("ascii")
        )
        return read_summary(output)
    except Exception as exc:
        save(
            output / "failed.json",
            dict(when=utc(), error=str(exc), kind=type(exc).__name__),
        )
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="动态历史成分研究，禁止实盘和覆盖存档")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.output)
