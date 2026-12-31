"""Local single-security research on the shared CN archive."""

import json
from typing import Literal
import pandas as pd
import numpy as np
from fastapi import HTTPException
from pydantic import BaseModel, Field, ConfigDict
from . import jobs, rooms, space_engine
from .cn_factor_catalog import GROUPS


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(pattern=r"^[0-9]{6}$")
    names: list[str] = Field(min_length=1, max_length=12)
    source: Literal["mit", "shared"] = "mit"
    train: bool = False


def features(d):
    p = d.close
    r = p.pct_change(fill_method=None)
    out = {
        "log_price": np.log(p),
        "ma_20d": p.rolling(20).mean(),
        "amount_ma_20d": d.turnover.rolling(20).mean(),
    }
    for n in (5, 21, 42, 63, 126, 252):
        out[f"return_{n}d"] = p.pct_change(n, fill_method=None)
        out[f"return_std_{n}d"] = r.rolling(n).std()
        out[f"high_low_{n}d"] = p.rolling(n).max() / p.rolling(n).min()
    for n in (60, 750):
        out[f"sharpe_{n}d"] = r.rolling(n).mean() / r.rolling(n).std()
    dif = p.ewm(span=12, adjust=False).mean() - p.ewm(span=26, adjust=False).mean()
    dea = dif.ewm(span=9, adjust=False).mean()
    gain = r.clip(lower=0).rolling(14).sum()
    position = (p - d.open) / (d.high - d.low)
    sign = np.sign(r)
    out.update(
        dif=dif,
        dea=dea,
        MACD=2 * (dif - dea),
        rsi=100 * gain / r.abs().rolling(14).sum(),
        price_position_ir_60d=position.rolling(60).mean() / position.rolling(60).std(),
        days_down_up=sign.groupby(sign.ne(sign.shift()).cumsum())
        .cumcount()
        .where(sign != 0, -1),
    )
    delta = p.diff()
    same = (delta.rolling(5).min() > 0) | (delta.rolling(5).max() < 0)
    out.update(
        alpha101_9=delta.where(same, -delta).where(delta.rolling(5).count() == 5),
        alpha101_12=-np.sign(d.volume.diff()) * delta,
        alpha101_23=(-d.high.diff(2))
        .where(d.high > d.high.rolling(20).mean(), 0)
        .where(d.high.rolling(20).count() == 20),
        alpha101_41=np.sqrt(d.high * d.low) - d.turnover / d.volume,
        alpha101_53=-((2 * p - d.low - d.high) / (p - d.low)).diff(9),
        alpha101_54=-(d.low - p) * (d.open / p) ** 5 / (d.low - d.high),
        alpha101_101=(p - d.open) / (d.high - d.low + 0.001),
    )
    return pd.DataFrame(out).replace([np.inf, -np.inf], np.nan)


def available():
    return sorted(
        set(
            features(
                pd.DataFrame(
                    {
                        k: [1.0, 2.0]
                        for k in ["open", "high", "low", "close", "turnover", "volume"]
                    }
                )
            )
        )
        & {n for names in GROUPS.values() for n in names}
    )


def evaluate(d, names, train):
    x = features(d)[names]
    y = d.close.shift(-1) / d.close - 1
    result = []
    for name in names:
        pairs = pd.concat([x[name], y], axis=1).dropna()
        ic = pairs.rank().corr().iloc[0, 1] if len(pairs) >= 20 else np.nan
        v = x[name].iloc[-1]
        result.append(
            dict(
                name=name,
                value=float(v) if np.isfinite(v) else None,
                samples=len(pairs),
                ic=float(ic) if np.isfinite(ic) else None,
            )
        )
    report = dict(
        metrics=result, start=d.date.iloc[0], day=d.date.iloc[-1], bars=len(d)
    )
    if train:
        valid = x.notna().all(axis=1) & y.notna()
        X = x[valid].to_numpy()
        Y = y[valid].to_numpy()
        if len(Y) < 80 or x.iloc[-1].isna().any():
            raise ValueError("有效样本不足 80 条或末日因子缺失，请减少长窗口因子")
        split = int(len(Y) * 0.8)
        mean = X[:split].mean(axis=0)
        scale = X[:split].std(axis=0)
        if (scale < 1e-12).any():
            raise ValueError("训练段含常量因子")
        z = (X - mean) / scale
        intercept = float(Y[:split].mean())
        w = np.linalg.solve(
            z[:split].T @ z[:split] + np.eye(len(names)),
            z[:split].T @ (Y[:split] - intercept),
        )
        pred = z[split:] @ w + intercept
        report.update(
            model="Ridge",
            weights=w.tolist(),
            mean=mean.tolist(),
            scale=scale.tolist(),
            intercept=intercept,
            trainCount=split,
            testCount=len(Y) - split,
            mae=float(np.mean(abs(pred - Y[split:]))),
            baseline=float(np.mean(abs(Y[split:]))),
            forecast=float(((x.iloc[-1].to_numpy() - mean) / scale) @ w + intercept),
        )
    return report


def run(body):
    from .data_browser import cn_only, enrich_cn_bars

    room = rooms.current.get()
    with cn_only(), jobs.connect() as db:
        if len(set(body.names)) != len(body.names) or set(body.names) - set(
            available()
        ):
            raise HTTPException(422, "请使用受支持且不重复的本地因子")
        rows = jobs.sql(
            db,
            """SELECT day,price,source FROM ws_prices WHERE market='CN' AND symbol=? AND (source LIKE 'ellendan/a-share-prices@%' OR (?=1 AND source LIKE 'tdx_cn@%')) ORDER BY day DESC LIMIT 1600""",
            (body.symbol, int(body.source == "shared")),
        ).fetchall()[::-1]
        if len(rows) < 2:
            raise HTTPException(422, "此来源缺少该证券的历史数据")
        try:
            space_engine.check_uses(
                rows, "factor", *(["training", "validation"] if body.train else [])
            )
            bars = [
                dict(date=r["day"], close=r["price"] / 10000, source=r["source"])
                for r in rows
            ]
            enrich_cn_bars(jobs.data_root(), body.symbol, bars)
            if any("turnover" not in b for b in bars):
                raise ValueError("缺少对应行情归档")
            report = evaluate(pd.DataFrame(bars), body.names, body.train)
            report.update(
                symbol=body.symbol,
                names=body.names,
                source=body.source,
                versions=sorted({r["source"] for r in rows}),
            )
            if body.train:
                jobs.sql(
                    db,
                    "INSERT INTO ws_spaces VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                    (
                        room.uid,
                        "CN",
                        json.dumps(
                            dict(
                                cash=space_engine.INITIAL,
                                equity=space_engine.INITIAL,
                                positions={},
                                day="",
                            )
                        ),
                        "[]",
                    ),
                )
                report["model_id"] = space_engine.record(
                    db, (room.uid, "CN"), "cn_ridge", report
                )
            return report
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc


def history():
    from .data_browser import cn_only

    room = rooms.current.get()
    with cn_only(), jobs.connect() as db:
        return dict(
            names=available(),
            models=[
                dict(json.loads(r["body"]), model_id=r["id"], created=r["created"])
                for r in jobs.sql(
                    db,
                    "SELECT id,created,body FROM ws_records WHERE uid=? AND market='CN' AND kind='cn_ridge' ORDER BY created DESC LIMIT 20",
                    (room.uid,),
                )
            ],
        )


class Binding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    names: list[str] = Field(max_length=202)
    mode: Literal["none","industry","size","both"]="none"


def profile(body=None, *, details=False):
    from .cn_matrix import ALL
    from .data import utc

    room = rooms.current.get()
    if room.market != "CN":
        if body is None:
            return []
        raise HTTPException(403, "仅限中国市场")
    with rooms.activate(rooms.DEFAULT), jobs.connect() as db:
        if body is not None:
            if len(set(body.names)) != len(body.names) or set(body.names) - set(
                ALL
            ):
                raise HTTPException(422, "无效因子组合")
            jobs.sql(
                db,
                "INSERT INTO ws_cn_selection VALUES(?,?,?,?) ON CONFLICT(uid,market) DO UPDATE SET names=excluded.names,updated=excluded.updated",
                (room.uid, room.market, json.dumps(body.model_dump()), utc()),
            )
            return body.names
        row = jobs.sql(
            db,
            "SELECT names FROM ws_cn_selection WHERE uid=? AND market=?",
            (room.uid, room.market),
        ).fetchone()
        value=json.loads(row["names"]) if row else []
        cfg=Binding(names=value) if isinstance(value,list) else Binding(**value)
        return cfg.model_dump() if details else cfg.names
