"""Point-in-time projections of sealed horizon results, with optional actuals."""

import json
import numpy as np
import pandas as pd

from . import jobs
from .data import load, reopen, sessions
from .outcomes import design
from .research import PREDICTION_STATES, PREDICTION_CODES
from .trials import protected


def view(report, horizon, day, variant):
    run = report["run_id"]
    out = jobs.data_root() / "runs" / run
    plan = report["protocol"].get("learning")
    if not plan or horizon not in plan["periods"]:
        raise ValueError("该实验没有对应的三分类预测，请选用新版训练记录")
    observations = {}
    with jobs.connect() as db:
        if variant == "forward":
            if not day:
                day = jobs.sql(
                    db,
                    "SELECT max(decision) AS day FROM paper_forecasts WHERE run_id=? AND id LIKE ?",
                    (run, "%-forward"),
                ).fetchone()["day"]
            records = [
                json.loads(row["body"])
                for row in jobs.sql(
                    db,
                    "SELECT body FROM paper_forecasts WHERE run_id=? AND decision=? AND id LIKE ?",
                    (run, day, "%-forward"),
                )
            ]
            from .trials import blinded
            if blinded(db,run):
                raise ValueError("独立终检封存前隐藏预测与结果")
            if not records:
                raise ValueError("该日期没有新增预测")
            frame = pd.DataFrame(records)
        else:
            day = day or report["snapshot"]["end"]
            frame = pd.read_parquet(
                out / "predictions.parquet", filters=[("decision", "=", day)]
            )
            frame = frame[(frame.model == "incremental") == (variant == "incremental")]
            if frame.empty:
                raise ValueError("所选模型在该交易日没有预测")
            historical = pd.read_parquet(
                out / "path-outcomes.parquet",
                filters=[("id", "in", frame.id.tolist()), ("horizon", "=", horizon)],
            )
            observations = {r["id"]: r for r in historical.to_dict("records")}
        for key in frame.id:
            row = jobs.sql(
                db,
                "SELECT body FROM path_actuals WHERE run_id=? AND id=? AND horizon=?",
                (run, key, horizon),
            ).fetchone()
            if row:
                item = json.loads(row["body"])
                if not protected(day, item["exit"]):
                    observations[key] = item
    tag = frame.model.iloc[0]
    sid = frame.snapshot.iloc[0]
    model = load(out / "models" / tag / "model.json")
    card = model["horizons"][str(horizon)]
    bars, meta = reopen(jobs.data_root(), sid)
    if plan.get("network"):
        from .center_rights import snapshot

        snapshot(meta, "validation", "factor")
    t = pd.Timestamp(day)
    latest = bars.loc[bars.date == t].set_index("symbol")
    if plan.get("network"):
        from .outcomes import known_volatility

        close, div, split = (
            bars.loc[bars.date <= t]
            .pivot(index="date", columns="symbol", values=k)
            .tail(21)
            for k in ("close", "dividend", "split")
        )
        daily = ((close + div) * split / close.shift(1)).iloc[1:].to_numpy()
        scale = dict(zip(close.columns, known_volatility(daily)[-1], strict=True))
    if variant == "forward":
        from .learning import inputs

        panel, names, x, _ = inputs(bars[bars.date <= t], plan)
        features = pd.DataFrame(x[-1], columns=names, index=panel["close"].columns[:-1])
    else:
        features = pd.read_parquet(
            out / "features.parquet", filters=[("date", "=", t)]
        ).set_index("symbol")
    calendar = sessions(t, t + pd.Timedelta(days=2 * horizon + 20))
    end = calendar.open.iloc[1].isoformat()
    values = []
    prefix = f"h{horizon}_"
    info = features.iloc[0]
    regime = (
        "高波动"
        if info.market_vol >= 0.02
        else "上涨"
        if info.market_return >= 0
        else "下跌"
    )
    for record in frame[frame.eligible].to_dict("records"):
        symbol = record["symbol"]
        cols = features.loc[symbol, model["names"]].to_numpy(dtype=float)
        z = design(cols, card)
        terms = z * np.asarray(card["beta"])[:, 0]
        if not np.isclose(terms.sum(), record[prefix + "return"]):
            raise ValueError("输入因子与封存预测不符")
        order = np.argsort(-np.abs(terms[1:]))
        effects = [
            dict(
                name=card["factors"][i],
                value=float(cols[card["columns"][i]]),
                effect=float(terms[i + 1]),
            )
            for i in order
        ]
        scores = {
            k: record[prefix + k]
            for k in (
                "up",
                "flat",
                "down",
                "return",
                "net",
                "excess",
                "volatility",
                "drawdown",
                "lower",
                "upper",
                "rank",
            )
        }
        if plan.get("network"):
            for field in (
                "q05",
                "q50",
                "q95",
                "extreme",
                "stop",
                "illiquid",
                "raw_up",
                "deviation",
            ):
                scores[field] = record[prefix + field]
            scores.update(
                status=PREDICTION_STATES[int(record[prefix + "state"])],
                priority=record["opportunity"]
                if horizon == 20
                else scores["net"]
                - 0.25 * scores["drawdown"]
                - 0.5 * max(0, -scores["q05"]),
                band=max(
                    plan["band_bp"] / 10000,
                    plan["risk_band"] * scale[symbol] * np.sqrt(horizon),
                ),
                mix={k: record["weight_" + k] for k in plan["experts"]},
                experts={
                    k: record[k + "_return" if k != "linear" else k]
                    for k in plan["experts"]
                },
                blend_horizon=20,
                disagreement=record["disagreement"],
                blended=record["expected_return"],
                probability=record["probability"],
            )
            price = float(latest.loc[symbol, "close"])
            risk = (
                "HIGH"
                if scores["extreme"] >= 0.5 or scores["drawdown"] >= 0.1
                else "MEDIUM"
                if scores["stop"] >= 0.5 or scores["drawdown"] >= 0.05
                else "LOW"
            )
            scores["projection"] = dict(
                prediction_id=f"{record['id']}-h{horizon}",
                instrument_id=symbol,
                prediction_time=record["recorded_at"],
                data_available_until=record["as_of"],
                entry_reference_time=end,
                target_time=calendar.close.iloc[horizon].isoformat(),
                horizon_days=horizon,
                model_version=f"{run}/{tag}",
                ensemble_version=f"{run}/{tag}/mixture-20" if horizon == 20 else None,
                factor_version=plan["engine"],
                dataset_version=sid,
                market_regime=regime,
                probability_up=scores["up"],
                probability_down=scores["down"],
                probability_flat=scores["flat"],
                expected_return=scores["return"],
                expected_excess_return=scores["excess"],
                expected_net_return=scores["net"],
                return_quantile_05=scores["q05"],
                return_quantile_50=scores["q50"],
                return_quantile_95=scores["q95"],
                reference_price=price,
                reference_price_interval=[
                    max(0.0, price * (1 + scores[k])) for k in ("q05", "q95")
                ],
                predicted_volatility=scores["volatility"],
                predicted_drawdown=scores["drawdown"],
                extreme_loss_probability=scores["extreme"],
                stop_probability=scores["stop"],
                illiquidity_probability=scores["illiquid"],
                uncertainty=record[prefix + "uncertainty"],
                risk_level=risk,
                top_contributing_factors=effects[:5],
                event_evidence_ids=[],
                data_quality_status=meta["quality"],
                environment=record["environment"],
                prediction_status=PREDICTION_CODES[int(record[prefix + "state"])],
                outcome_status="MATURED" if record["id"] in observations else "PENDING",
            )
        values.append(
            dict(
                symbol=symbol,
                id=record["id"],
                price=float(latest.loc[symbol, "close"]),
                as_of=record["as_of"],
                expires_at=record.get("expires_at", end),
                effects=effects,
                intercept=float(terms[0]),
                actual=observations.get(record["id"]),
                **scores,
            )
        )
    values.sort(
        key=lambda v: (
            v.get("status", "可用") != "可用",
            -v.get("priority", v["rank"]),
            v["symbol"],
        )
    )
    return dict(
        run_id=run,
        day=day,
        model=tag,
        snapshot=sid,
        quality=meta["quality"],
        environment=frame.environment.iloc[0],
        horizon=horizon,
        target_day=str(calendar.index[horizon].date()),
        rows=values,
        regime=regime,
        calibration=card["probability_calibration"],
        history=card["history"],
        alpha=card["alpha"],
        features=card["factors"],
        coverage=plan["coverage"],
        band_bp=plan["band_bp"],
        metrics=report["competition"]["horizons"][str(horizon)],
    )
