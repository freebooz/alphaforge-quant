"""Point-in-time masks for a changing index membership. Observability is not listing."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

import duckdb
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .data import HORIZON, load, sessions
from .history import checksum

# Round-off at a flat round trip must not change the binary label across libm builds.
RETURN_ZERO_ATOL = 1e-12

FEATURES = (
    "return_5",
    "return_20",
    "return_60",
    "volatility_20",
    "intraday",
    "amplitude",
    "log_dollar_volume_20",
    "volume_ratio",
)


@dataclass
class Panel:
    dates: pd.DatetimeIndex
    symbols: list[str]
    member: np.ndarray
    observed: np.ndarray
    halted: np.ndarray
    opening: np.ndarray
    close: np.ndarray
    high: np.ndarray
    low: np.ndarray
    volume: np.ndarray
    split: np.ndarray
    dividend: np.ndarray


@dataclass
class Masks:
    valid: np.ndarray
    openable: np.ndarray
    warm: np.ndarray
    rank: np.ndarray
    adv: np.ndarray
    x: np.ndarray
    y: np.ndarray

    def pool(self, size=None):
        """Only the liquidity order of eligible D0 observations enters selection."""
        return (self.rank > 0) & (self.rank <= (size or self.rank.shape[1]))


def archive(root: Path, meta, since="2015-01-02", *, until=None, execution_only=False,
            check=lambda: None) -> Panel:
    """Load in bounded ticker batches. Never restrict the population to end-date members."""
    base = root / "raw" / "history"
    cache = base / meta["raw_cache"]
    if (
        not re.fullmatch(r"\d{4}-\d{2}-\d{2}", meta["raw_cache"])
        or cache.resolve().parent != base.resolve()
        or not re.fullmatch(r"[a-f0-9]{20}", meta["snapshot"])
        or load(root / "history" / meta["snapshot"] / "manifest.json") != meta
    ):
        raise ValueError("归档标识或版本不一致")
    for name in (
        "prices.parquet",
        "membership_intervals.parquet",
        "no_trade_days.csv",
        "recycled_tickers.csv",
        "exit_gaps.csv",
    ):
        if checksum(cache / name) != meta["sources"][name]["sha256"]:
            raise ValueError(f"归档校验失败 {name}")
    dates = sessions(since, min(until or meta["members"]["end"], meta["members"]["end"])).index
    intervals = pd.read_parquet(cache / "membership_intervals.parquet")
    intervals = intervals.loc[
        (intervals.start <= dates[-1])
        & (intervals.end.isna() | (intervals.end > dates[0]))
    ]
    symbols = sorted(set(intervals.ticker))
    if execution_only:
        # Prune empty columns only. Membership and warm-up still gate every signal.
        with duckdb.connect(config={"threads": 2, "memory_limit": "384MB"}) as db:
            db.from_parquet(str(cache / "prices.parquet")).create_view("bars")
            names = db.execute("SELECT DISTINCT ticker FROM bars WHERE source='yahoo' AND date BETWEEN ? AND ?",
                               [dates[0].to_pydatetime(), dates[-1].to_pydatetime()]).fetchall()
        intervals = intervals.loc[intervals.ticker.isin({r[0] for r in names})]
        symbols = sorted(set(intervals.ticker) - {"SPY"}) + ["SPY"]
    recycled = set(pd.read_csv(cache / "recycled_tickers.csv").ticker)
    shape = (len(dates), len(symbols))
    axis = pd.Index(symbols)
    member = np.zeros(shape, bool)
    for r in intervals.itertuples():
        j = axis.get_loc(r.ticker)
        i = dates.searchsorted(r.start)
        k = len(dates) if pd.isna(r.end) else dates.searchsorted(r.end)
        if i >= k or member[i:k, j].any():
            raise ValueError(f"成分区间为空或重叠 {r.ticker}")
        member[i:k, j] = True
    observed = np.zeros(shape, bool)
    halted = np.zeros(shape, bool)
    exclusions = pd.read_csv(cache / "no_trade_days.csv", parse_dates=["date"])
    i, j = dates.get_indexer(exclusions.date), axis.get_indexer(exclusions.ticker)
    ok = (i >= 0) & (j >= 0)
    halted[i[ok], j[ok]] = True
    cols = {
        k: np.full(shape, np.nan)
        for k in ("open", "close", "high", "low", "volume", "stock_splits", "dividends")
    }
    with duckdb.connect(config={"threads": 2, "memory_limit": "384MB"}) as db:
        db.from_parquet(str(cache / "prices.parquet")).create_view("bars")
        for start in range(0, len(symbols), 64):
            check()
            db.register("batch", pd.DataFrame({"ticker": symbols[start : start + 64]}))
            frame = db.execute(
                """SELECT ticker,date,source,open,close,high,low,volume,
                       stock_splits,dividends FROM bars SEMI JOIN batch USING(ticker)
                   WHERE date>=? ORDER BY ticker,date""",
                [dates[0].to_pydatetime()],
            ).df()
            if frame.duplicated(["ticker", "date"]).any():
                raise ValueError("同一时点存在重复行情")
            i, j = dates.get_indexer(frame.date), axis.get_indexer(frame.ticker)
            selected = i >= 0
            observed[i[selected], j[selected]] = True
            supported = (
                frame.source.eq("yahoo") & ~frame.ticker.isin(recycled)
            ).to_numpy()
            # Undo only vendor split scaling. Include trailing factors after the cutoff
            # to recover share units. Event-day decisions are checked separately.
            factor = frame.stock_splits.replace(0.0, 1.0).where(supported, 1.0)
            if not (np.isfinite(factor) & (factor > 0)).all():
                raise ValueError("拆股因子无效，禁止推测历史单位")
            scale = (
                factor[::-1].groupby(frame.ticker, sort=False).cumprod()[::-1] / factor
            )
            valid = selected & supported
            for key, values in cols.items():
                data = frame[key]
                if key == "volume":
                    data = (data / scale).round()
                elif key == "stock_splits":
                    data = factor
                else:
                    data = (data * scale).round(4)
                values[i[valid], j[valid]] = data[valid].to_numpy()
    return Panel(dates, symbols, member, observed, halted, *cols.values())


def audit_archive(root: Path, meta):
    """Reconcile the complete 50-year membership archive against its published ledger."""
    folder = root / "history" / meta["snapshot"]
    if folder.resolve().parent != (root / "history").resolve():
        raise ValueError("归档目录无效")
    for name, sha in meta["checksums"].items():
        if Path(name).name != name or checksum(folder / name) != sha:
            raise ValueError(f"长期归档校验失败 {name}")
    with duckdb.connect(config={"threads": 2, "memory_limit": "384MB"}) as db:
        db.from_parquet(str(folder / "members.parquet")).create_view("members")
        rows, tickers, prices, complete, invalid, halted = db.execute(
            """SELECT count(*),count(distinct ticker),sum(actual_price),
               sum(actual_price and valid_bar),
               countif(date < member_from OR date >= member_until),
               countif(halt_reason is not null) FROM members"""
        ).fetchone()
        sources = db.execute(
            """SELECT source,count(*),sum(actual_price AND valid_bar) FROM members
               GROUP BY source ORDER BY source"""
        ).fetchall()
    daily = pd.read_csv(folder / "coverage-by-date.csv", parse_dates=["date"])
    calendar = sessions(meta["requested_start"], meta["requested_end"]).index
    missing = int((daily.expected - daily.records).sum())
    result = dict(
        rows=rows,
        tickers=tickers,
        observed=prices,
        full_ohlcv=complete,
        missing=missing,
    )
    if (
        invalid
        or not pd.DatetimeIndex(daily.date).equals(calendar)
        or any(meta["members"][key] != value for key, value in result.items())
        or daily.records.sum() != rows
        or daily.ohlcv.sum() != complete
        or daily.observed.sum() != prices
        or (daily.records > daily.expected).any()
    ):
        raise ValueError("原始归档、成员区间、交易日或逐日汇总不一致")
    return dict(
        result,
        sessions=len(calendar),
        start=str(calendar[0].date()),
        end=str(calendar[-1].date()),
        halted_or_carried=halted,
        observed_incomplete=prices - complete,
        missing_after_end=int(
            daily.loc[daily.date > meta["members"]["end"], "expected"].sum()
        ),
        sources={key: dict(rows=n, full_ohlcv=m) for key, n, m in sources},
    )


def _rolling(a, n, method="mean"):
    return getattr(pd.DataFrame(a).rolling(n, min_periods=n), method)().to_numpy()


def samples(p: Panel, *, rational_splits=False) -> Masks:
    """A missing or unsupported bar invalidates only its own feature/label paths."""
    if len(p.dates) <= 60 or p.member.shape != (len(p.dates), len(p.symbols)):
        raise ValueError("动态窗口不足或证券轴错误")
    c, o, v, s, d = p.close, p.opening, p.volume, p.split, p.dividend
    supported = (s >= 1) & (s == np.trunc(s))
    if rational_splits:
        # Support common stock ratios without interpreting arbitrary spin-off factors.
        for denominator in range(2, 21):
            supported |= (s > 0) & (np.abs(s * denominator - np.rint(s * denominator)) < 1e-8)
    openable = (
        p.observed
        & ~p.halted
        & np.isfinite(o)
        & (o > 0)
        & np.isfinite(s)
        & supported
        & np.isfinite(d)
        & (d >= 0)
    )
    valid = (
        openable
        & np.isfinite(c)
        & np.isfinite(v)
        & np.isfinite(p.low)
        & np.isfinite(p.high)
        & (v > 0)
        & (p.low > 0)
        & (p.high >= np.maximum(c, o))
        & (p.low <= np.minimum(c, o))
    )
    close = np.where(valid, c, np.nan)
    prev = np.full_like(close, np.nan)
    prev[1:] = close[:-1] / np.where(valid[1:], s[1:], np.nan)
    daily = (close + d) / prev - 1
    logret = np.log1p(daily)
    value = close * v
    amount = _rolling(value, 20)
    # ADV and the volume ratio use shares in contemporaneous units.
    units = np.cumprod(np.where(valid, s, 1), axis=0)
    volume = np.where(valid, v / units, np.nan)
    average = _rolling(volume, 20)
    x = np.empty((*c.shape, len(FEATURES)), dtype=np.float32)
    for k, n in enumerate((5, 20, 60)):
        x[:, :, k] = np.expm1(_rolling(logret, n, "sum"))
    x[:, :, 3] = _rolling(daily, 20, "std")
    intraday_gross = close / np.where(valid, o, np.nan)
    x[:, :, 4] = intraday_gross - 1
    x[:, :, 5] = (p.high - p.low) / close
    x[:, :, 6] = np.log1p(amount)
    x[:, :, 7] = _rolling(volume, 5) / average
    warm = valid & np.isfinite(x).all(axis=2)
    # Liquidity ties are resolved by the frozen alphabetical ticker axis.
    order = np.argsort(
        np.where(p.member & warm, -amount, np.inf), axis=1, kind="stable"
    )
    rank = np.where(p.member & warm, np.argsort(order, axis=1) + 1, 0).astype(np.int32)
    # D1 open -> D20 close. D1 dividend belongs to the previous holder.
    # Require complete D1..D20 observations, even when the name later leaves the pool.
    future = _rolling(logret, HORIZON - 1, "sum")[HORIZON:]
    y = np.full_like(close, np.nan)
    y[:-HORIZON] = np.exp(future) * intraday_gross[1 : 1 - HORIZON] - 1
    y[np.abs(y) <= RETURN_ZERO_ATOL] = 0.0
    return Masks(valid, openable, warm, rank, average * units, x, y)


def write_masks(path: Path, p: Panel, m: Masks):
    """Persist daily information and target maturity independently of any pool cap."""
    from contextlib import ExitStack

    with ExitStack() as stack:
        writer = None
        for start in range(0, len(p.dates), 128):
            ix = slice(start, start + 128)
            days = p.dates[ix]
            n = len(days)
            end = p.dates[start + HORIZON : start + HORIZON + n]
            matured = np.isfinite(m.y[ix])
            ready = np.full(n, np.datetime64("NaT"), dtype="datetime64[ms]")
            ready[: len(end)] = end.to_numpy()
            can_buy = m.rank[ix] > 0
            table = pa.table(
                dict(
                    date=np.repeat(days.to_numpy(), len(p.symbols)),
                    symbol=np.tile(p.symbols, n),
                    member=p.member[ix].ravel(),
                    observed=p.observed[ix].ravel(),
                    halted=p.halted[ix].ravel(),
                    missing=(~p.observed[ix]).ravel(),
                    valid=m.valid[ix].ravel(),
                    warm=m.warm[ix].ravel(),
                    liquidity_rank=m.rank[ix].ravel(),
                    predict=can_buy.ravel(),
                    can_buy=can_buy.ravel(),
                    can_sell=m.valid[ix].ravel(),
                    ready_day=np.repeat(ready, len(p.symbols)),
                    label_observed=matured.ravel(),
                    train=(can_buy & matured).ravel(),
                )
            )
            if writer is None:
                writer = stack.enter_context(
                    pq.ParquetWriter(path, table.schema, compression="zstd")
                )
            writer.write_table(table)
