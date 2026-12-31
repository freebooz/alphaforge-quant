"""Bounded, per-date cross-sectional diagnostics. No orders or saved models."""

import re
from threading import BoundedSemaphore
import numpy as np
import pandas as pd
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from . import cn_accounts as accounts, cn_matrix as matrix, jobs, lake, center_rights

capacity = BoundedSemaphore(1)


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid")
    names: list[str] = Field(min_length=1, max_length=6)
    source: Literal["mit", "shared", "free"] = "mit"
    mode: Literal["none", "industry", "size", "both"] = "none"
    days: int = Field(default=20, ge=5, le=60)


def stats(x, y):
    ok = x.notna() & y.notna()
    a = x.where(ok)
    b = y.where(ok)
    n = ok.sum(axis=1)
    eligible = (n >= 30) & (a.nunique(axis=1) > 1) & (b.nunique(axis=1) > 1)
    if not eligible.any():
        return {"status": "有效截面不足", "coverage": int(n.max())}
    a, b = a.loc[eligible], b.loc[eligible]
    r = a.rank(axis=1, pct=True)
    ic = a.corrwith(b, axis=1)
    ric = r.corrwith(b.rank(axis=1, pct=True), axis=1)
    groups = [
        b.where((r > i / 5) & (r <= (i + 1) / 5)).mean(axis=1).mean() for i in range(5)
    ]

    def val(v):
        return float(v) if np.isfinite(v) else None

    return dict(
        status="已评价",
        coverage=int(n.loc[eligible].mean()),
        sessions=len(a),
        ic=val(ic.mean()),
        rankIC=val(ric.mean()),
        ir=val(ric.mean() / ric.std()) if ric.std() > 0 else None,
        groups=[val(x) for x in groups],
        spread=val(groups[-1] - groups[0]),
        last=str(a.index[-1].date()),
    )


def read_panel(con, root, body):
    if body.source == "shared":
        center_rights.require(["tdx_cn"], "factor", "validation")
    # Revisions are immutable. Pick precisely one release per source/day/symbol.
    if body.source == "free":
        files = [str(root / "research-current.parquet")]
    elif body.source == "mit":
        with jobs.connect() as db:
            row = jobs.sql(
                db,
                "SELECT source FROM ws_prices WHERE market='CN' AND source LIKE 'ellendan/a-share-prices@%' ORDER BY day DESC LIMIT 1",
            ).fetchone()
        if not row:
            raise ValueError("缺少免费行情归档")
        revision = row["source"].split("@")[-1]
        if not re.fullmatch("[a-f0-9]{12}", revision):
            raise ValueError("归档标识异常")
        files = [str(root / ("ellendan-" + revision + ".parquet"))]
    else:
        with jobs.connect() as db:
            sources = jobs.sql(
                db,
                "SELECT DISTINCT source FROM ws_prices WHERE market='CN' AND (source LIKE 'tdx_cn@%' OR source LIKE 'ellendan/a-share-prices@%')",
            ).fetchall()
        files = []
        for row in sources:
            match = re.fullmatch(
                r"(tdx_cn|ellendan/a-share-prices)@([a-f0-9]{12})", row["source"]
            )
            if match:
                files.append(
                    str(
                        root
                        / (
                            ("tdx-" if match[1] == "tdx_cn" else "ellendan-")
                            + match[2]
                            + ".parquet"
                        )
                    )
                )
    if not files:
        raise ValueError("缺少行情归档")
    con.read_parquet(files).create_view("bars")
    longest = max(
        [65] + [int(n) for key in body.names for n in re.findall(r"(\d+)d", key)]
    )
    if "alpha101_7" in body.names or "turnover_ma_20d_120d" in body.names:
        longest = max(120, longest)
    if "rsrs" in body.names:
        longest = max(620, longest)
    if "dividend_yield_3y_avg" in body.names:
        longest = max(756, longest)
    if "alpha101_19" in body.names or "alpha101_52" in body.names:
        longest = max(251, longest)
    if "beta_consistency_1320d_000300" in body.names:
        longest = 1381
    first = con.execute(
        "select min(day) from (select distinct day from bars order by day desc limit ?)",
        [longest + body.days + 3],
    ).fetchone()[0]
    df = con.execute(
        "select symbol,day,close,open,high,low,volume*100 as volume,turnover*1000 as turnover from bars where day>=?",
        [first],
    ).df()
    df["day"] = pd.to_datetime(df.day)
    df = df.drop_duplicates(["day", "symbol"], keep=False)
    table = df.set_index(["day", "symbol"]).unstack()
    p = {k: table[k] for k in ("open", "close", "high", "low", "volume", "turnover")}
    return p


def supplement(con, root, p, names):
    c = p["close"]

    def align(df, col):
        return df.pivot(index="date", columns="stock_code", values=col).reindex_like(c)

    keys = set(names)
    if keys.intersection(
        {
            "earnings_to_price",
            "book_to_market",
            "sales_to_market",
            "float_size",
            "small_cap_reversal_21d",
        }
        | set(matrix.GROUPS["Liquidity"]) - {"amount_ma_20d"}
    ):
        frame = con.execute(
            "SELECT * FROM read_parquet(?) WHERE date BETWEEN ? AND ? AND stock_code IN (SELECT unnest(?))",
            [
                str(root / "valuation-3a98b9915419.parquet"),
                c.index[0],
                c.index[-1],
                list(c.columns),
            ],
        ).df()
        for key in ["turn", "pe_ttm", "pb_mrq", "ps_ttm", "circ_mv"]:
            p[key] = align(frame, key)
        p["turn"] = p["turn"] / 100
    if any(re.search("_000(001|300)$", k) for k in keys):
        frame = con.execute(
            "SELECT * FROM read_parquet(?)",
            [str(root / "index_daily-caa400e751f1.parquet")],
        ).df()
        for code, series in frame.groupby("index_code"):
            for k, col in [("volume_", "volume"), ("index_", "close")]:
                p[k + code] = series.set_index("date")[col].reindex(c.index)
    if "dividend_yield_3y_avg" in keys:
        frame = con.execute(
            """select stock_code,ex_date as date,sum(cash_dividend)/10 as cash from read_parquet(?) where progress='实施' and ann_date<=ex_date group by 1,2""",
            [str(root / "dividends-cc7829b8aef3.parquet")],
        ).df()
        frame["date"] = pd.to_datetime(frame.date)
        p["cash"] = align(frame, "cash").fillna(0).where(c.notna())
    if keys.intersection(
        accounts.ACCOUNT | {"size", "nl_size", "float_size", "small_cap_reversal_21d"}
    ):
        cap = pd.read_parquet(root / "capital-current.parquet")
        cap["pub"] = pd.to_datetime(cap.pub) + pd.Timedelta(days=1)
        for k, col in [("mv", "SHARES"), ("circ_mv", "FLOAT")]:
            sh = (
                cap.pivot(index="pub", columns="symbol", values=col)
                .reindex(columns=c.columns)
                .ffill()
                .reindex(c.index, method="ffill")
            )
            p[k] = p.get(k, c * sh).fillna(c * sh)
    if keys.intersection(accounts.ACCOUNT):
        frame = pd.read_parquet(root / "accounting-current.parquet")
        frame = frame[frame.symbol.isin(c.columns)]
        for key in keys.intersection(accounts.ACCOUNT):
            p[key] = accounts.panel(key, frame, c, p.get("mv"))


def evaluate(body):
    from .data_browser import cn_only

    context = cn_only()
    if set(body.names) - matrix.ALL or len(set(body.names)) != len(body.names):
        raise HTTPException(422, "因子标识无效或重复")
    if not capacity.acquire(blocking=False):
        raise HTTPException(409, "已有截面评价正在运行，请稍后重试")
    try:
        with context, lake.engine() as con:
            root = jobs.data_root() / "shared" / "CN"
            from . import cn_snapshot

            revision = cn_snapshot.latest()
            if not revision:
                raise ValueError("多源快照未发布")
            frozen = cn_snapshot.Frozen(revision)
            p = read_panel(
                con,
                frozen
                if body.source == "free"
                and "research-current.parquet" in frozen.mapping
                else root,
                body,
            )
            sector, cap = cn_snapshot.inputs(p, body.names, frozen, body.mode)
            c = p["close"]
            y = (c.shift(-1) / c - 1).iloc[-body.days - 1 : -1]
            results = []
            for name in body.names:
                x = (
                    matrix.clean(matrix.compute(name, p))
                    .where(c.notna())
                    .reindex(y.index)
                )
                raw = stats(x, y)
                neutral = cn_snapshot.residual(
                    x,
                    sector.reindex_like(x) if sector is not None else None,
                    cap.reindex_like(x) if cap is not None else None,
                )
                results.append(dict(name=name, raw=raw, **stats(neutral, y)))
            return dict(
                items=results,
                revision=revision,
                mode=body.mode,
                venues={
                    k: int(
                        c.iloc[-1].loc[c.columns.str.startswith(prefix)].notna().sum()
                    )
                    for k, prefix in [("SH", "6"), ("SZ", ("0", "3")), ("BJ", "920")]
                },
                source=body.source,
                universe=int(c.tail(body.days + 1).notna().any().sum()),
                end=str(c.index[-1].date()),
                start=str(y.index[0].date()),
            )
    except (KeyError, ValueError, FileNotFoundError) as e:
        raise HTTPException(422, str(e)) from e
    finally:
        capacity.release()
