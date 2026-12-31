"""Single-security price-only studies. Never submits an order or promotes a model."""

import json
from datetime import date
import numpy as np
import pandas as pd
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import (
    daily_archive as archive,
    data,
    jobs,
    rooms,
    runtime_control,
    space_engine,
    spaces,
)


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    symbol: str = Field(min_length=1, max_length=12)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    through: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


def evaluate(bars, market, lot):
    """Predict close[t+2]/close[t+1] using information through close[t]."""
    if len(bars) < 220:
        raise ValueError("该证券至少需要 220 条真实日线")
    if rooms.current.get().market != market:
        raise ValueError("交易日历与研究市场不一致")
    frame = pd.DataFrame(bars[-1250:])
    frame.index = pd.to_datetime(frame.date)
    calendar = data.sessions(frame.date.iloc[0], frame.date.iloc[-1])
    if (
        frame.index.has_duplicates
        or not frame.index.is_monotonic_increasing
        or not frame.index.isin(calendar.index).all()
    ):
        raise ValueError("日期重复或超出交易日历")
    # Missing sessions stay missing. Discard every window crossing one.
    c = frame.close.reindex(calendar.index).astype(float)
    if not np.isfinite(c.dropna()).all() or (c.dropna() <= 0).any():
        raise ValueError("收盘价异常")
    daily = c.pct_change(fill_method=None)
    factors = pd.DataFrame(
        {
            "r1": daily,
            "r5": c / c.shift(5) - 1,
            "r20": c / c.shift(20) - 1,
            "vol20": daily.rolling(20).std(),
        }
    )
    target = daily.shift(-2)
    last = len(c) - 2
    # Leave a full session between the two ledgers. The last backtest
    # liquidation never shares a fill day with the first replay entry.
    cut = last - 41
    if c.iloc[cut - 20 :].isna().any() or daily.abs().iloc[cut - 19 :].gt(0.25).any():
        raise ValueError("评估区间缺少连续交易日或存在待复核的大幅波动")
    # Purge labels maturing at or after the first held-out decision.
    eligible = daily.abs().rolling(22).max().shift(-2) <= 0.25
    train = pd.concat([factors, target.rename("target")], axis=1).iloc[: cut - 2]
    train = train.loc[eligible.iloc[: cut - 2]].dropna()
    if len(train) < 150:
        raise ValueError("剔除缺口及异常窗口后训练样本不足")
    x = train[factors.columns].to_numpy()
    y = train.target.to_numpy()
    mean, scale = x.mean(0), x.std(0)
    if (scale < 1e-10).any():
        raise ValueError("特征缺少变化")
    z = (x - mean) / scale
    beta = np.linalg.solve(z.T @ z + np.eye(z.shape[1]), z.T @ (y - y.mean()))
    predictions = ((factors.iloc[cut:last].to_numpy() - mean) / scale) @ beta + y.mean()
    if not np.isfinite(predictions).all():
        raise ValueError("模型参数异常")

    def day(i):
        return c.index[i].date().isoformat()

    def ledger(a, b):
        # Each period starts flat. The scheduled final liquidation is fixed ex ante.
        capital = space_engine.INITIAL
        cash, shares, fees = capital, 0, 0
        fills = []
        for i in range(a, b + 1):
            price = round(c.iloc[i + 1] * 10000)
            if price <= 0 or abs(c.iloc[i + 1] * 10000 - price) > 1e-5:
                raise ValueError("无效成交精度")
            want = i < b and predictions[i - cut] > 0.001
            if want == bool(shares):
                continue
            # No claims of fillability on one-price or limit sessions.
            bar = frame.loc[c.index[i + 1]]
            if (
                bar.high <= bar.low
                or bar.volume <= 0
                or (market == "CN" and abs(daily.iloc[i + 1]) >= 0.095)
            ):
                raise ValueError("模拟成交日可能存在涨跌停或流动性限制，请更换证券")
            qty = lot if want else shares
            amount = price * qty
            fee = (amount + 999) // 1000
            if qty > bar.volume or (want and amount + fee > cash):
                raise ValueError("模拟资金或当日成交量不足一手")
            cash += (-amount if want else amount) - fee
            fees += fee
            shares = qty if want else 0
            fills.append(
                dict(
                    signal=day(i),
                    fill=day(i + 1),
                    side="buy" if want else "sell",
                    quantity=qty,
                    price=price / 10000,
                    fee=fee / 10000,
                    cash=cash / 10000,
                )
            )
        return dict(
            start=day(a + 1),
            end=day(b + 1),
            trades=len(fills),
            fees=fees / 10000,
            initial=capital / 10000,
            final=cash / 10000,
            net=cash / capital - 1,
            fills=fills,
            mae=float(
                np.mean(
                    np.abs(predictions[a - cut : b - cut] - target.iloc[a:b].to_numpy())
                )
            ),
        )

    return dict(
        protocol="price-ridge-v1",
        samples=len(train),
        missing=int(c.isna().sum()),
        train_start=str(train.index[0].date()),
        train_end=day(c.index.get_loc(train.index[-1]) + 2),
        model=dict(
            features=list(factors.columns),
            mean=mean.tolist(),
            scale=scale.tolist(),
            coefficients=beta.tolist(),
            intercept=float(y.mean()),
        ),
        backtest=ledger(cut, cut + 20),
        replay=ledger(cut + 21, last),
    )


def room_context():
    if not rooms.bound.get():
        raise HTTPException(403, "请先选择交易市场")
    room = rooms.current.get()
    if room.market == "US" and room.uid != "owner":
        raise HTTPException(403, "美股研究版仅限本机数据持有人使用")
    return room


def status():
    if (
        rooms.bound.get()
        and rooms.current.get().market == "US"
        and rooms.current.get().uid != "owner"
    ):
        return dict(archive=None, note="该美股研究版仅限本机数据持有人使用")
    room = room_context()
    with rooms.activate(rooms.DEFAULT), jobs.connect() as db:
        try:
            meta = archive.latest(db, room.market)
            if not meta:
                return {"archive": None}
            archive.prices(meta)
            archive.require(room.market, "training", "factor", "validation", "backtest")
        except (OSError, ValueError, KeyError) as exc:
            return dict(
                archive=None,
                note=str(exc) if type(exc) is ValueError else "归档原件或凭据异常",
            )
        fields = (
            "revision",
            "provider",
            "imported",
            "first",
            "last",
            "rows",
            "symbols",
            "default",
        )
        latest = jobs.sql(
            db,
            """SELECT id,created,body FROM ws_records WHERE uid=? AND market=?
            AND kind='daily_study' ORDER BY created DESC LIMIT 1""",
            (room.uid, room.market),
        ).fetchone()
        result = None
        if latest:
            item = json.loads(latest["body"])
            if item["revision"] == meta["revision"]:
                result = dict(id=latest["id"], created=latest["created"], **item)
        return dict(archive={k: meta[k] for k in fields}, result=result)


def run(body: Request):
    room = room_context()
    try:
        with jobs.connect() as private:
            if not all(
                runtime_control.allowed(private, k)
                for k in ("training", "backtest", "simulation")
            ):
                raise ValueError("训练、回测或模拟已暂停")
            if jobs.sql(private, "SELECT frozen FROM paper_stop").fetchone()["frozen"]:
                raise ValueError("模拟已冻结")
        with (
            rooms.activate(rooms.DEFAULT),
            spaces.scoped(room.uid, room.market, True) as (db, key, space, _),
        ):
            if (
                not all(
                    runtime_control.allowed(db, k)
                    for k in ("training", "backtest", "simulation")
                )
                or jobs.sql(db, "SELECT frozen FROM paper_stop").fetchone()["frozen"]
            ):
                raise ValueError("全局控制已暂停或冻结模拟")
            if json.loads(space["portfolio"]).get("paused"):
                raise ValueError("当前市场已暂停模拟")
            meta = archive.latest(db, room.market, body.revision)
            archive.require(room.market, "training", "factor", "validation", "backtest")
            if body.through and not meta["first"] <= body.through <= meta["last"]:
                raise ValueError("截止日期超出归档范围")
            end = date.fromisoformat(body.through) if body.through else None
            rows = archive.read(meta, body.symbol, end=end)
            if not rows:
                raise ValueError("该证券不在此版归档内")
            lot = (
                archive.HK_LOTS[body.symbol]
                if room.market == "HK"
                else 100
                if room.market == "CN"
                else 1
            )
            with rooms.activate(room):
                result = evaluate(rows, room.market, lot)
            result.update(
                symbol=body.symbol,
                revision=body.revision,
                market=room.market,
                lot=lot,
                provider=meta["provider"],
                currency=room.currency,
                through=rows[-1]["date"],
            )
            ident = space_engine.record(db, key, "daily_study", result)
            return dict(id=ident, **result)
    except (ValueError, OSError, KeyError) as exc:
        raise HTTPException(
            422, str(exc) if type(exc) is ValueError else "请核对归档及证券代码"
        ) from exc
