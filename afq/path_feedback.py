"""Append-only multi-horizon research feedback, independent of execution and fills."""

import json

import numpy as np
import pandas as pd

from . import jobs
from .data import sessions
from .outcomes import horizon_targets
from .validation import eligibility


def outcomes(rows, days, symbols, calendar, horizon, truth):
    """All inputs here are mature, indexed by decision rather than exit date."""
    ix = (days, symbols)
    actual = truth["return"][ix]
    direction = truth["three"][ix].astype(int)
    if not np.isfinite(actual).all():
        raise ValueError("未成熟多周期收益")

    def forecast(key):
        return rows[f"h{horizon}_{key}"].to_numpy()

    probability = np.column_stack([forecast(k) for k in ("down", "flat", "up")])
    if (
        not np.isfinite(probability).all()
        or np.any(probability < 0)
        or not np.allclose(probability.sum(1), 1)
    ):
        raise ValueError("三分类概率无效")
    ready = calendar.close.iloc[days + horizon] + pd.Timedelta(minutes=5)
    results = pd.DataFrame(
        dict(
            id=rows.id.to_numpy(),
            horizon=horizon,
            entry=calendar.index[days + 1].strftime("%Y-%m-%d"),
            exit=calendar.index[days + horizon].strftime("%Y-%m-%d"),
            ready_at=ready.map(lambda t: t.isoformat()).to_numpy(),
            observed_return=actual,
            error=actual - forecast("return"),
            direction=direction,
            correct=forecast("three") == direction,
            brier=np.square(probability - np.eye(3)[direction + 1]).sum(1),
            volatility=truth["volatility"][ix],
            drawdown=truth["drawdown"][ix],
            volatility_error=truth["volatility"][ix] - forecast("volatility"),
            drawdown_error=truth["drawdown"][ix] - forecast("drawdown"),
            covered=(actual >= forecast("lower")) & (actual <= forecast("upper")),
            event=truth["event"][ix].astype(int),
            duration=truth["duration"][ix].astype(int),
            risk_adjusted=truth["risk_adjusted"][ix],
            excess=truth["excess"][ix],
        )
    )
    if "extreme" in truth:
        for key in ("extreme", "stop", "illiquid", "trough", "threshold"):
            results[key] = truth[key][ix]
        results["cause"] = np.select(
            [
                results.extreme.astype(bool) & (forecast("extreme") < 0.5),
                results.illiquid.astype(bool) & (forecast("illiquid") < 0.5),
                ~results.covered,
                ~results.correct & (probability.max(1) >= 0.7),
                ~results.correct,
            ],
            [
                "尾部损失低估",
                "流动性收缩低估",
                "区间失覆盖",
                "高置信方向错误",
                "方向偏差",
            ],
            "命中",
        )
    return results


def historical_feedback(out, panel, cal, targets, active, verify=False):
    rows = pd.read_parquet(out / "predictions.parquet")
    dates = cal.index.get_indexer(pd.to_datetime(rows.decision))
    symbols = panel["close"].columns[:-1].get_indexer(rows.symbol)
    if (dates < 0).any() or (symbols < 0).any():
        raise ValueError("多周期预测键错误")
    eligible = active[dates, symbols]
    frames, counts = [], {}
    for h, truth in targets.items():
        mask = eligible & (dates + h < len(cal))
        frames.append(outcomes(rows[mask], dates[mask], symbols[mask], cal, h, truth))
        counts[str(h)] = dict(
            mature=int(mask.sum()), pending=int(eligible.sum() - mask.sum())
        )
    results = pd.concat(frames, ignore_index=True)
    file = out / "path-outcomes.parquet"
    if verify:
        pd.testing.assert_frame_equal(results, pd.read_parquet(file), check_exact=True)
    else:
        results.to_parquet(file, index=False)
    return counts


def register(db, run, rows, periods, calendar):
    # Keep longer paths pending even when the main 20-session label already exists.
    for row in rows:
        if not row["eligible"]:
            continue
        i = calendar.get_loc(pd.Timestamp(row["decision"]))
        for h in periods:
            if i + h >= len(calendar):
                jobs.sql(
                    db,
                    "INSERT INTO path_pending VALUES(?,?,?,?,?)",
                    (run, row["id"], h, i + h, json.dumps(row, allow_nan=False)),
                )


def settle(db, run, panel, plan, snapshot, stamp):
    index = panel["close"].index
    pending = jobs.sql(
        db,
        """SELECT p.* FROM path_pending p LEFT JOIN path_actuals a
        ON a.id=p.id AND a.horizon=p.horizon WHERE p.run_id=? AND p.due_index<? AND a.id IS NULL""",
        (run, len(index)),
    ).fetchall()
    if not pending:
        return
    targets = horizon_targets(panel, eligibility(panel), plan=plan)
    cal = sessions(index[0], index[-1])
    for h, truth in targets.items():
        selected = [row for row in pending if row["horizon"] == h]
        if not selected:
            continue
        rows = pd.DataFrame([json.loads(row["body"]) for row in selected])
        days = index.get_indexer(pd.to_datetime(rows.decision))
        symbols = panel["close"].columns[:-1].get_indexer(rows.symbol)
        if (
            (symbols < 0).any()
            or (days < 0).any()
            or not np.array_equal(days + h, [r["due_index"] for r in selected])
        ):
            raise ValueError("到期记录与历史行情不一致")
        for rec in outcomes(rows, days, symbols, cal, h, truth).to_dict("records"):
            if pd.Timestamp(stamp) < pd.Timestamp(rec["ready_at"]):
                raise ValueError("行情尚不可见，禁止提前结算")
            rec.update(snapshot=snapshot, recorded_at=stamp)
            jobs.sql(
                db,
                "INSERT INTO path_actuals VALUES(?,?,?,?)",
                (run, rec["id"], h, json.dumps(rec, allow_nan=False)),
            )
