"""Read-only verification of paper forecasts, signed historical runs and shadow controls."""

import json
import re
from .rooms import cached as lru_cache
from collections import defaultdict
from io import BytesIO

import numpy as np

from . import jobs, sim_store
from .data import digest
from .sim_kpi_events import quality, outcome
from .sim_kpi_analytics import performance, contiguous, execution_metrics


def archived(db, b):
    # Only the explicit lifetime evaluation reads older settled labels.
    seen = set()
    seq = 0
    while True:
        rows = jobs.sql(
            db,
            "SELECT seq,body FROM sim_events WHERE account=? AND kind='OUTCOME' AND seq>? ORDER BY seq LIMIT 512",
            (b["id"], seq),
        ).fetchall()
        for r in rows:
            seq = r["seq"]
            e = json.loads(r["body"])
            row = outcome(e)
            if row and row[0] not in seen:
                seen.add(row[0])
                yield row
        if len(rows) < 512:
            break


def _distribution(values):
    bins = np.histogram(values, bins=np.linspace(0, 1, 11))[0] + 0.5
    return bins / bins.sum()


@lru_cache(maxsize=12)
def _frozen(folder, seal, horizon, modified):
    # Only fold-4 is reloaded by forward.predict. The earlier validation
    # folds and incremental experiment do not describe this model.
    import pandas as pd

    manifest = (folder / "checksums.json").read_bytes()
    if digest(manifest) != seal:
        raise ValueError("清单与登记不符")
    raw = (folder / "predictions.parquet").read_bytes()
    if digest(raw) != json.loads(manifest)["predictions.parquet"]:
        raise ValueError("预测归档已变更")
    frame = pd.read_parquet(
        BytesIO(raw),
        columns=["decision", "probability"],
        filters=[
            ("environment", "=", "paper-replay"),
            ("model", "=", "fold-4"),
            ("eligible", "=", True),
            ("horizon", "=", horizon),
        ],
    )
    if frame.decision.nunique() < 20 or not frame.probability.between(0, 1).all():
        raise ValueError("参考样本不完整")
    return frame.decision.max(), len(frame), _distribution(frame.probability)


def drift(db, b, profile):
    def missing(reason):
        return dict(psi=None, reason=reason)

    run = profile["model"]
    sample = profile["distribution"]
    if (
        b["mode"] == "replay"
        or run != b["model"]
        or not profile["version"]
        or profile["version"] != b["version"]
        or not profile["horizon"]
        or not re.fullmatch("[a-f0-9]{32}", run or "")
    ):
        return missing("缺少同版本前瞻证据")
    if sample["days"] < 20:
        return missing("当前窗口不足 20 个有效决策日")
    record = jobs.sql(
        db, "SELECT sha256 FROM run_seals WHERE run_id=?", (run,)
    ).fetchone()
    if not record:
        return missing("未登记冻结参考分布")
    folder = jobs.data_root() / "runs" / run
    try:
        files = [folder / "checksums.json", folder / "predictions.parquet"]
        if any(not p.resolve().is_relative_to(folder.resolve()) for p in files):
            return missing("参考归档路径异常")
        last, n, base = _frozen(
            folder,
            record["sha256"],
            profile["horizon"],
            tuple(p.stat().st_mtime_ns for p in files),
        )
        if last >= sample["first"]:
            return missing("参考期与当前窗口重叠")
    except (OSError, ValueError, KeyError, TypeError):
        return missing("冻结参考归档缺失或校验失败")
    current = np.asarray(sample["bins"])
    psi = float(((current - base) * np.log(current / base)).sum())
    return dict(psi=psi, through=last, count=n)


def scores(db, b, h, window):
    keys = list(h.days)[-120:]
    if b["day"] not in keys:
        keys.append(b["day"])
    cache = (window, b["day"], len(h.days), b["model"], b["version"], b["strategy"])
    if cache in h.quality_cache:
        return h.quality_cache[cache]
    if window in ("all", "version"):
        rows = archived(db, b)
    else:
        rows = (
            row for d in keys[-int(window) :] for row in h.results.get(d, {}).values()
        )
    groups = defaultdict(list)
    seen = set()
    for pid, binding, regime, p, y, x, accepted, decision in rows:
        if pid in seen:
            continue
        seen.add(pid)
        if window == "version" and binding[:3] != (
            b["model"],
            b["version"],
            b["strategy"],
        ):
            continue
        groups[binding].append((regime, (p, y, x, accepted, decision, binding)))
    result = []
    for binding, values in groups.items():
        parts = defaultdict(list)
        dates = {v[4] for _, v in values if v[4]}
        for regime, v in values:
            parts["市况 · " + str(regime or "未记录")].append(v)
            parts["方向 · 看涨" if v[0] > 0.5 else "方向 · 非上涨"].append(v)
            parts[
                "置信度 · 至少70%" if max(v[0], 1 - v[0]) >= 0.7 else "置信度 · 低于70%"
            ].append(v)
            parts[
                "风控 · 通过"
                if v[3] is True
                else "风控 · 未通过"
                if v[3] is False
                else "风控 · 未核验"
            ].append(v)
        result.append(
            dict(
                model=binding[0],
                version=binding[1],
                strategy=binding[2],
                strategy_version=binding[3],
                horizon=binding[4],
                distribution=dict(
                    days=len(dates),
                    first=min(dates, default=None),
                    bins=_distribution([v[0] for _, v in values]).tolist(),
                ),
                metrics=quality([v for _, v in values]),
                segments={k: quality(v) for k, v in parts.items()},
            )
        )
    result.sort(
        key=lambda r: (
            r["model"] != b["model"] or r["version"] != b["version"],
            -r["metrics"]["samples"],
        )
    )
    if len(h.quality_cache) >= 6:
        h.quality_cache.clear()
    h.quality_cache[cache] = result
    return result


def evaluation(db, b, h, window):
    groups = {k: scores(db, b, h, k) for k in {"20", "60", "120", window}}
    return dict(
        quality={
            k: rows[0]["metrics"] if len(rows) == 1 else quality([])
            for k, rows in groups.items()
        },
        profiles=[dict(p, drift=drift(db, b, p)) for p in groups[window]],
        invalid_outcomes=sum(h.invalid.values()),
        settled=sum(row["metrics"]["samples"] for row in groups[window]),
    )


def reference(db, b, h, rows, prior):
    """Do not automatically select the best historical experiment or a winning control."""
    points = ([prior] if prior else []) + rows
    result = dict(
        basis="日结",
        start=points[0]["day"] if points else None,
        end=rows[-1]["day"] if rows else None,
        sessions=max(0, len(points) - 1),
        paper={},
        historical=None,
        shadows=[],
        market={},
        reasons=[],
    )
    issues = result["reasons"]
    if len(points) < 2 or not contiguous(points):
        issues.append("缺少连续交易日及前置净值")
        return result
    benchmark = all((r.get("benchmark") or 0) > 0 for r in points)
    result["paper"] = performance(points, benchmark)
    result["paper"].update(execution_metrics(h, points))
    if benchmark:
        result["market"] = performance(
            [
                dict(
                    day=r["day"], net_return=r["benchmark"] / points[0]["benchmark"] - 1
                )
                for r in points
            ],
            False,
        )
    else:
        issues.append("同期基准不完整")
    if b["mode"] == "replay":
        issues.append("回放仅展示历史表现")
        return result
    if h.rotated:
        issues.append("存在模型轮换，无法将整段收益归属于单一版本")
    if not b["model"]:
        issues.append("未绑定模型，缺少同源样本外回测")
    elif not h.rotated:
        try:
            report = jobs.sealed_report(b["model"], readonly=True)
            hist = report["backtest"]
            path = hist["strategies"][b["strategy"]]
            dates = hist["dates"]
            if (
                report["run_id"] != b["model"]
                or not dates
                or dates[-1] >= points[0]["day"]
                or path.get("frozen", path.get("metrics", {}).get("frozen", True))
            ):
                issues.append("历史区间重叠或回测结果被冻结")
            else:
                metrics = path["metrics"]
                result["historical"] = dict(
                    start=dates[0],
                    end=dates[-1],
                    sessions=len(dates),
                    metrics={
                        k: metrics.get(k)
                        for k in (
                            "net_return",
                            "max_drawdown",
                            "sharpe",
                            "sortino",
                            "calmar",
                            "cagr",
                            "turnover",
                            "cost_usd",
                            "utilization",
                            "win_rate",
                            "payoff",
                            "profit_factor",
                            "trades",
                            "excess",
                        )
                    },
                )
                result["historical"]["metrics"]["frequency"] = (
                    metrics.get("trades", 0) / len(dates)
                    if metrics.get("trades") is not None
                    else None
                )
                issues.append(
                    "同源回测仅作跨时期参考，成本、资金、风险和成交假设未证明等价"
                )
        except (ValueError, KeyError, TypeError, OSError):
            issues.append("缺少可复核的同源回测签章或策略")
    if b["mode"] != "shadow":
        for row in jobs.sql(
            db,
            "SELECT * FROM sim_accounts WHERE mode='shadow' AND id<>? ORDER BY id LIMIT 25",
            (b["id"],),
        ):
            try:
                other = sim_store.read(row)
            except (ValueError, KeyError, TypeError):
                continue
            mismatch = [
                label
                for key, label in (
                    ("model", "模型"),
                    ("version", "版本"),
                    ("strategy", "策略"),
                    ("initial", "初始资金"),
                    ("lag", "结算"),
                    ("fee", "佣金"),
                    ("slip", "滑点"),
                    ("precision", "撮合"),
                    ("stop", "止损"),
                    ("take", "止盈"),
                    ("trail", "保护"),
                    ("costing", "核算"),
                    ("watch", "股票池"),
                )
                if b.get(key) != other.get(key)
            ]
            records = jobs.sql(
                db,
                "SELECT body FROM sim_events WHERE account=? AND kind='DAY' ORDER BY seq DESC LIMIT ?",
                (other["id"], len(points) + 1),
            ).fetchall()
            days = {d["day"]: d for d in (json.loads(x["body"]) for x in records)}
            aligned = [days.get(x["day"]) for x in points]
            if not all(aligned):
                mismatch.append("日期")
            stats = performance(aligned, False) if all(aligned) else {}
            result["shadows"].append(
                dict(name=other["name"], differences=mismatch, metrics=stats)
            )
    if not result["shadows"]:
        issues.append("暂无独立影子账户")
    return result
