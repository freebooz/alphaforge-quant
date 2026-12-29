"""Point-in-time projections of sealed horizon results, with optional actuals."""

import json
import numpy as np
import pandas as pd

from . import jobs
from .data import load, reopen, sessions
from .outcomes import design


def view(report, horizon, day, variant):
    run = report["run_id"]
    out = jobs.ROOT / "runs" / run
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
                observations[key] = json.loads(row["body"])
    tag = frame.model.iloc[0]
    sid = frame.snapshot.iloc[0]
    model = load(out / "models" / tag / "model.json")
    card = model["horizons"][str(horizon)]
    bars, meta = reopen(jobs.ROOT, sid)
    t = pd.Timestamp(day)
    latest = bars.loc[bars.date == t].set_index("symbol")
    if variant == "forward":
        from .learning import inputs

        panel, names, x, _ = inputs(bars[bars.date <= t], plan)
        features = pd.DataFrame(x[-1], columns=names, index=panel["close"].columns[:-1])
    else:
        features = pd.read_parquet(
            out / "features.parquet", filters=[("date", "=", t)]
        ).set_index("symbol")
    end = sessions(t, t + pd.Timedelta(days=14)).open.iloc[1].isoformat()
    values = []
    prefix = f"h{horizon}_"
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
    values.sort(key=lambda v: (-v["rank"], v["symbol"]))
    info = features.iloc[0]
    return dict(
        run_id=run,
        day=day,
        model=tag,
        snapshot=sid,
        quality=meta["quality"],
        environment=frame.environment.iloc[0],
        horizon=horizon,
        rows=values,
        regime="高波动"
        if info.market_vol >= 0.02
        else "上涨"
        if info.market_return >= 0
        else "下跌",
        calibration=card["probability_calibration"],
        history=card["history"],
        alpha=card["alpha"],
        features=card["factors"],
        coverage=plan["coverage"],
        band_bp=plan["band_bp"],
        metrics=report["competition"]["horizons"][str(horizon)],
    )
