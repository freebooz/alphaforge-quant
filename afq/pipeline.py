"""Three expanding-window evaluations and a separate final paper replay."""

from __future__ import annotations
import os
import platform
import time
from pathlib import Path
import numpy as np
import pandas as pd
import torch
import lightgbm
from .data import (
    HORIZON,
    WINDOW,
    digest,
    features,
    save,
    sessions,
    snapshot,
    symbol_axis,
    utc,
    eligible,
)
from .execution import CORE
from .report import write_report
from .validation import eligibility, coverage, economics, apply_verdict
from .policy import FAMILY, TARGET, TRIAL_BUDGET
from .models import Forecast, valid_dates, split
from .outcomes import horizon_targets, fit_targets
from . import competition, robustness
from .policy import (
    COMPARISONS,
    CAPITAL,
    FREEZE,
    SINGLE,
    TOP_K,
    GROSS,
    ADV,
    FEE,
    COST_BP,
    VERSION,
)
from .research import (
    replay,
    diagnostic,
    drift,
    bootstrap,
    gate,
)

PROTOCOL = {
    "competition": competition.PROTOCOL,
    "rules": competition.RULES,
    "feature_version": "daily-26-v2",
    "label_version": "next-open-path-v1",
    "universe_version": "member-at-decision-v1",
    "protocol": FAMILY,
    "trial_budget": TRIAL_BUDGET,
    "selection_adjustment": "Bonferroni",
    "target_exposure": TARGET,
    "cost_multipliers": [0, 1, 2, 3],
    "holdout": "prospective shadow only",
    "version": VERSION,
    "window": WINDOW,
    "horizon": HORIZON,
    "seed": 42,
    "primary": "ensemble",
    "benchmark": "equal",
    "rebalance": "month-end -> next open",
    "capital_usd": CAPITAL / 100,
    "fee_usd": FEE / 100,
    "adverse_bps": COST_BP,
    "weight_cap": SINGLE,
    "max_drawdown_freeze": FREEZE,
    "top_k": TOP_K,
    "gross_budget": GROSS,
    "max_participation_adv20": ADV,
    "evaluation": "expanding 3 x 252 sessions, then 126 sessions replay",
    "rule": "non-degenerate direction above majority, positive excess and 95% lower bound above zero, risk and ledger pass, >=126 prospective sessions, manual review",
}
LIMITATIONS = [
    "训练、校准、排名与评估使用决策当日成分。固定候选池仍有选样偏差，缺少退市结算时不得外推。",
    "历史日线按收盘后五分钟可见回放，并非供应商当时的原始到达记录。",
    "缺少行业与时点财报，使用 26 项市场及量价特征。固定平均排名融合，不自动晋升。",
    "开盘撮合使用历史成交容量上限及不利价格偏移。除息确认应收，缺派息日时不转可用现金。现金不计息。",
    "结果按末日收盘盯市，未扣强制清仓成本、税费、订阅与计算运营成本。",
    "独立封存及真实前瞻尚未完成。本地模拟回放不计入真实前瞻天数。",
]


def subset(out, indices):
    return {k: v[indices] for k, v in out.items() if k != "momentum"}


def fit_once(
    folder,
    x,
    y,
    names,
    cal,
    ids,
    epochs,
    seed,
    tag,
    axis,
    check,
    active,
    previous=None,
    *,
    targets,
    resume,
):
    dates = cal.index
    train, val, calibration = split(int(ids[0]))
    ready = cal.close + pd.Timedelta(minutes=5)
    for source, target in [(train, val), (val, calibration), (calibration, ids)]:
        if not eligible(ready.iloc[source[-1] + HORIZON], cal.open.iloc[target[0]]):
            raise ValueError("标签跨越保留区间")
    torch.manual_seed(seed)
    stats = x[train][active[train]].astype(float)
    if not len(stats):
        raise ValueError("无有效训练成分")
    model = Forecast(
        names,
        stats.mean(0).astype("float32"),
        np.maximum(stats.std(0), 1e-9).astype("float32"),
    )
    parent = None
    stream = None
    if previous is not None:
        # Retain the parent neural network and its scaler. Refit the ranker.
        parent, watermark, path = previous
        model = Forecast.reload(path, names, axis)
        recent = train[train > watermark]
        if not len(recent) or not active[recent].any():
            raise ValueError("没有新增成熟训练样本，保留父版本")
        older = train[train <= watermark]
        rng = np.random.default_rng(seed)
        buffer = rng.choice(older, size=min(len(older), len(recent)), replace=False)
        train = np.sort(np.r_[recent, buffer])
        stream = {
            "recent": len(recent),
            "optimizer_state": "reset",
            "tree_update": "refit",
            "last_consumed": str(dates[train[-1]].date()),
            "new_samples": int(active[recent].sum()),
            "replayed_samples": int(active[buffer].sum()),
            "replay": len(buffer),
            "parent": parent,
            "sessions": dates[train].strftime("%Y-%m-%d").tolist(),
        }
    if resume:
        from .checkpoints import EpochCheckpoint

        directory, identity = resume
        model.checkpoint = EpochCheckpoint(
            directory / (tag + ".pt"),
            dict(
                identity,
                tag=tag,
                train=train.tolist(),
                decision=int(ids[0]),
                seed=seed,
                parent=parent,
                epochs=epochs,
            ),
        )
    model.fit(x, y, train, val, calibration, epochs, seed, check, active=active)
    model.targets = fit_targets(x, targets, active, names, int(ids[0]))

    def period(ix):
        return [str(dates[ix[0]].date()), str(dates[ix[-1]].date()), len(ix)]

    boundaries = {
        "train": period(train),
        "valid": period(val),
        "calibrate": period(calibration),
        "test": period(ids),
        "last_calibration_label": str(dates[calibration[-1] + HORIZON].date()),
    }
    meta = model.save(
        folder / tag,
        {
            "tag": tag,
            "axis": axis,
            "seed": seed,
            "boundaries": boundaries,
            "incremental": stream,
            "role": "candidate" if parent else "research",
            "protocol": PROTOCOL["protocol"],
            "device": "cpu",
            "epochs_limit": epochs,
            "optimizer": "AdamW",
            "batch_size_max": 256,
            "weights": [0.25] * 4,
        },
    )
    before = model.predict(x, ids[:3], names, active=active)
    restored = Forecast.reload(folder / tag, names, axis)
    output = restored.predict(x, ids, names, active=active)
    for key in output:
        np.testing.assert_allclose(output[key][:3], before[key], atol=1e-6, rtol=1e-5)
    stable = ids[ids + HORIZON <= ids[-1]]
    note = {
        "model": tag,
        "boundaries": boundaries,
        "parameters": meta["parameters"],
        "best_epoch": meta["best_epoch"],
        "reload_match": True,
        "psi": dict(zip(names, drift(x, train, ids, active))),
        "samples": {
            key: int(active[ix].sum())
            for key, ix in (
                ("train", train),
                ("validation", val),
                ("calibration", calibration),
                ("test", ids),
            )
        },
        "update": stream,
        "calibrated": meta["calibration"][2],
        "calibration_audit": meta["calibration_audit"],
        "train_up_share": model.comparison["up_share"],
        "contest": competition.compare_models(
            subset(output, stable - ids[0]), y[stable], active[stable]
        ),
        "training_loss": model.history,
        "resumed_epochs": model.resumed_epochs,
        "parent": parent,
        "diagnostics": diagnostic(
            subset(output, stable - ids[0]), y[stable], active[stable]
        ),
    }
    return output, note, int(train[-1])


def research(
    root,
    run_id,
    epochs=5,
    offline=False,
    local=None,
    trial=None,
    parent_run=None,
    annual_cost_usd=None,
    progress=print,
    check=lambda: None,
):
    if os.environ.get("AFQ_MODE", "paper") not in ("research", "paper"):
        raise ValueError("仅允许研究和本地模拟")
    if not 1 <= epochs <= 50:
        raise ValueError("训练轮数需在 1 至 50 之间")
    start_clock = time.perf_counter()
    torch.set_num_threads(min(2, os.cpu_count() or 1))
    torch.use_deterministic_algorithms(True)
    out = root / "runs" / run_id
    out.mkdir(parents=True, exist_ok=False)
    progress("正在校验快照")
    raw, meta = snapshot(root, local, offline)
    if trial:
        from .trials import protected

        if protected(meta["start"], meta["end"]):
            raise ValueError("输入与未封存的独立终检日期重叠")
        if trial["spec"].get("annual_cost_usd") != annual_cost_usd:
            raise ValueError("费用与试验登记不一致")
        if (
            trial["spec"].get("competition") != competition.PROTOCOL
            or trial["spec"].get("rules") != competition.RULES
        ):
            raise ValueError("模型竞赛未按研究协议登记")
    panel, names, x, y = features(raw)
    active = eligibility(panel)
    cal = sessions(meta["start"], meta["end"])
    dates = panel["close"].index
    axis = symbol_axis(panel["close"].columns)
    if axis != meta.get("axis", axis) or len(axis) > 32:
        raise ValueError("快照证券顺序或数量不匹配")
    symbols = axis[:-1]
    if not cal.index.equals(dates):
        raise ValueError("会话不一致")
    if not np.array_equal(valid_dates(x), np.arange(179, len(dates))):
        raise ValueError("数据缺失或特征窗口无效")
    if len(dates) < 1437:
        raise ValueError("需至少 1437 个完整交易日才能覆盖预登记区间")
    historical = len(dates) - 126
    first = historical - 3 * 252
    seed = PROTOCOL["seed"]
    stamp = utc()
    sources = sorted(Path(__file__).parent.glob("*.py")) + [
        Path(__file__).resolve().parents[1] / "crates/core/lib.rs"
    ]
    source_hash = digest(b"".join(p.read_bytes() for p in sources))
    lineage = None
    if parent_run:
        from .jobs import sealed_report
        from .data import reopen

        parent = sealed_report(parent_run, root)
        p = parent["protocol"]
        if p["version"] != VERSION or p["axis"] != axis or p["names"] != names:
            raise ValueError("自动学习父版本与当前输入不兼容")
        old, _ = reopen(root, p["snapshot"])
        if len(old) >= len(raw):
            raise ValueError("没有新增交易日")
        pd.testing.assert_frame_equal(
            old, raw.iloc[: len(old)], check_dtype=False, check_exact=True
        )
        tag = (
            "incremental"
            if parent.get("competition", {}).get("incremental_eligible")
            else "fold-4"
        )
        info = next(m for m in parent["models"] if m["model"] == tag)
        watermark = dates.get_loc(pd.Timestamp(info["boundaries"]["train"][1]))
        lineage = (
            parent_run + "/" + tag,
            watermark,
            root / "runs" / parent_run / "models" / tag,
        )
    contract = dict(
        PROTOCOL,
        trial=trial,
        parent_run=parent_run,
        annual_cost_usd=annual_cost_usd,
        execution_checks=True,
        run_id=run_id,
        snapshot=meta["snapshot"],
        axis=axis,
        created=stamp,
        names=names,
        epochs=epochs,
        source_sha256=source_hash,
        python=platform.python_version(),
        torch=str(torch.__version__),
        lightgbm=lightgbm.__version__,
        numpy=np.__version__,
        pandas=pd.__version__,
        platform=platform.platform(),
        core="Rust + Python" if CORE else "Python 参考实现",
    )
    save(out / "protocol.json", contract)
    frame = pd.DataFrame(
        x.reshape(-1, len(names)),
        index=pd.MultiIndex.from_product([dates, symbols], names=["date", "symbol"]),
        columns=names,
    )
    frame.reset_index().to_parquet(out / "features.parquet", index=False)
    targets = horizon_targets(panel, active)
    resume = None
    if trial:
        resume = (
            root / "checkpoints" / trial["job"],
            dict(
                snapshot=meta["snapshot"],
                axis=axis,
                names=names,
                source=source_hash,
                torch=contract["torch"],
                numpy=contract["numpy"],
                trial=trial["spec"],
            ),
        )
    predictions, extra, tags, models = train_models(
        out,
        x,
        y,
        names,
        cal,
        first,
        historical,
        axis,
        epochs,
        seed,
        progress,
        check,
        active,
        targets,
        lineage,
        resume=resume,
    )
    tests, paper, interval = evaluate_strategies(
        out, panel, predictions, extra, first, historical, len(dates), progress, check
    )
    progress("正在复算同成本对照与研究族区间")
    audit = economics(
        panel,
        predictions,
        first,
        historical,
        tests,
        paper,
        active,
        y,
        check,
        execution_checks=True,
        annual_cost_usd=annual_cost_usd,
    )
    stress = {
        k: audit["costs"][k]["strategies"]["ensemble"]["metrics"] for k in ("2", "3")
    }
    save(out / "models.json", models)
    counts = record_predictions(
        out, contract, cal, y, tags, predictions, extra, first, historical, active
    )
    last_ids = np.arange(first, historical - HORIZON)
    overall = diagnostic(subset(predictions, last_ids), y[last_ids], active[last_ids])
    joined = all(v["reconciled"] for v in (*tests.values(), *paper.values()))
    result = gate(
        interval["excess"],
        interval["low"],
        tests["ensemble"]["metrics"]["max_drawdown"],
        0,
        joined,
        overall["direction_ok"],
    )

    result = apply_verdict(result, audit)
    progress("复核逐折退化、模型对照、因子与资金容量")
    from .data import load

    card = load(out / "models" / "fold-1" / "model.json")["comparison"]
    stats = competition.diagnostics(
        predictions, extra, x, y, active, names, first, historical, targets, card
    )
    contest = competition.conclude(
        stats,
        models,
        paper,
        annual_cost_usd,
        robustness.stress(panel, predictions, first, historical, tests, check),
    )
    result = competition.veto(result, contest)
    from . import conditional

    if conditional.registered(contract, result):
        progress("按预登记补充一次条件分布对照，不参与审批")
        contest["followup"] = conditional.automatic(
            out, panel, x, y, names, active, check
        )

    def collect(records, a, b):
        return {
            "dates": dates[a:b].strftime("%Y-%m-%d").tolist(),
            "strategies": {
                k: {
                    "metrics": v["metrics"],
                    "nav": [n / 100 for n in v["nav"]],
                    "frozen": v["frozen"],
                }
                for k, v in records.items()
            },
        }

    report = {
        "run_id": run_id,
        "snapshot": meta,
        "protocol": contract,
        "backtest": collect(tests, first, historical),
        "paper": collect(paper, historical, len(dates)),
        "interval": interval,
        "stress": stress,
        "validation": audit,
        "coverage": coverage(active, first, historical),
        "models": models,
        "diagnostics": overall,
        "competition": contest,
        "limits": LIMITATIONS,
        "gate": result,
        "reconciled": joined,
        "forward_days": 0,
        **counts,
        "runtime_seconds": round(time.perf_counter() - start_clock, 3),
        "finished": utc(),
        "live_enabled": False,
    }
    check()
    save(out / "report.json", report)
    write_report(out, report)
    save(
        out / "checksums.json",
        {
            str(p.relative_to(out).as_posix()): digest(p.read_bytes())
            for p in sorted(out.rglob("*"))
            if p.is_file()
        },
    )
    return report


def train_models(
    out,
    x,
    y,
    names,
    cal,
    first,
    historical,
    axis,
    epochs,
    seed,
    progress,
    check,
    active,
    targets,
    lineage=None,
    *,
    resume=None,
):
    dates = cal.index
    predictions = competition.baselines(x, names, seed)
    tags = np.empty(len(dates), dtype=object)
    models = []
    previous = None
    for j, (a, b) in enumerate(
        [(first + 252 * i, first + 252 * (i + 1)) for i in range(3)]
        + [(historical, len(dates))]
    ):
        ids = np.arange(a, b)
        tag = f"fold-{j + 1}"
        progress(f"训练并重载 {tag}")
        outputs, note, mark = fit_once(
            out / "models",
            x,
            y,
            names,
            cal,
            ids,
            epochs,
            seed + j,
            tag,
            axis,
            check,
            active,
            targets=targets,
            resume=resume,
        )
        for k, v in outputs.items():
            if k not in predictions:
                predictions[k] = np.full(y.shape, np.nan, dtype=float)
            predictions[k][ids] = v
        tags[ids] = tag
        models.append(note)
        if j == 2:
            previous = lineage or (tag, mark, out / "models" / tag)
    progress("训练历史回放增量候选")
    ids = np.arange(historical, len(dates))
    challenger, info, _ = fit_once(
        out / "models",
        x,
        y,
        names,
        cal,
        ids,
        min(epochs, 3),
        81,
        "incremental",
        axis,
        check,
        active,
        previous,
        targets=targets,
        resume=resume,
    )
    models.append(info)
    extra = {k: v.copy() for k, v in predictions.items()}
    for k, v in challenger.items():
        extra[k][ids] = v
    return predictions, extra, tags, models


def evaluate_strategies(
    out, panel, predictions, extra, first, historical, total, progress, check
):
    progress("历史回测与成本压力测试")
    tests = {}
    for name in COMPARISONS:
        check()
        result = replay(
            panel,
            predictions,
            first,
            historical - 1,
            name,
            target=TARGET,
            exposures=True,
        )
        tests[name] = result
        save(out / f"backtest-{name}.json", result)

    interval = bootstrap(tests["ensemble"]["nav"], tests["equal"]["nav"])
    progress("本地模拟撮合与对账")
    paper = {}
    for key in (*COMPARISONS, "incremental"):
        check()
        res = replay(
            panel,
            extra if key == "incremental" else predictions,
            historical,
            total - 1,
            key,
            restart=True,
            exposures=True,
            target=TARGET,
        )
        paper[key] = res
        save(out / f"paper-{key}.json", res)
    return tests, paper, interval


def record_predictions(
    out, contract, cal, y, tags, primary, extra, first, historical, active
):
    dates = cal.index
    run_id = contract["run_id"]
    stamp = contract["created"]
    symbols = contract["axis"][:-1]
    pred_rows, labels = [], []
    counts = {}
    for incremental, predictions, start in [
        (False, primary, first),
        (True, extra, historical),
    ]:
        before = len(labels)
        recorded = len(pred_rows)
        for i in range(start, len(dates)):
            day = dates[i].strftime("%Y-%m-%d")
            for j, s in enumerate(symbols):
                pid = f"{run_id}-{day}-{s}" + ("-incremental" if incremental else "")
                pred_rows.append(
                    dict(
                        id=pid,
                        eligible=bool(active[i, j]),
                        decision=day,
                        symbol=s,
                        snapshot=contract["snapshot"],
                        recorded_at=stamp,
                        as_of=(cal.close.iloc[i] + pd.Timedelta(minutes=5)).isoformat(),
                        environment="historical" if i < historical else "paper-replay",
                        model="incremental" if incremental else tags[i],
                        horizon=HORIZON,
                        **{k: float(v[i, j]) for k, v in predictions.items()},
                    )
                )
                if i + HORIZON < len(dates):
                    labels.append(
                        dict(
                            id=pid,
                            entry=str(dates[i + 1].date()),
                            exit=str(dates[i + HORIZON].date()),
                            ready_at=(
                                cal.close.iloc[i + HORIZON] + pd.Timedelta(minutes=5)
                            ).isoformat(),
                            observed_return=float(y[i, j]),
                            error=float(y[i, j] - predictions["expected_return"][i, j]),
                        )
                    )
        prefix = "incremental_" if incremental else ""
        counts[prefix + "actuals"] = len(labels) - before
        counts[prefix + "pending"] = len(pred_rows) - recorded - len(labels) + before
    pd.DataFrame(pred_rows).to_parquet(out / "predictions.parquet", index=False)
    pd.DataFrame(labels).to_parquet(out / "outcomes.parquet", index=False)
    return counts
