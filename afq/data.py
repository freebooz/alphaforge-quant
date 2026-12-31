"""Immutable daily snapshots and causally constructed features."""

from .rooms import current as room_context
import hashlib
from .rooms import cached as lru_cache
import io
import json
import os
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import exchange_calendars as xc
import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

SOURCE = "dd4da7ba95f747ebb5fd80ffaad4d806682aa203"
URL = f"https://raw.githubusercontent.com/QuantConnect/Lean/{SOURCE}/Data/equity/usa"
SYMBOLS = ("AAPL", "AIG", "BAC", "IBM", "WM", "SPY")
START, END = "2010-01-04", "2021-03-31"
COLS = ["open", "high", "low", "close", "volume", "split", "dividend"]
WINDOW, HORIZON = 60, 20


def utc():
    return datetime.now(timezone.utc).isoformat()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fd:
        fd.write(data)
        fd.flush()
        os.fsync(fd.fileno())
    os.replace(fd.name, path)


def save(path, data):
    atomic(
        path,
        json.dumps(
            data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
        ).encode(),
    )


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


@lru_cache(maxsize=12)
def _calendar(first, last):
    return xc.get_calendar(
        "XNYS",
        start=pd.Timestamp(first, 1, 1) - pd.Timedelta(days=10),
        end=pd.Timestamp(last, 12, 31) + pd.Timedelta(days=40),
    )


def sessions(start, end):
    a, b = pd.Timestamp(start), pd.Timestamp(end)
    # Share an XNYS calendar across overlapping rolling windows. Slice to the
    # exact requested dates below, including early closes and ad hoc holidays.
    if room_context.get().market=="US":
        ex = _calendar(a.year // 10 * 10, b.year // 10 * 10 + 9)
    else:
        from .cn_calendar import get_calendar
        ex=get_calendar(room_context.get().exchange)
    cal = ex.schedule.loc[str(a.date()) : str(b.date()), ["open", "close"]].copy()
    cal.index = pd.DatetimeIndex(cal.index).tz_localize(None)
    return cal


def eligible(ready, cutoff, overlap=False):
    return (ready <= cutoff) & np.logical_not(overlap)


def asof(rows, cutoff, keys):
    return (
        rows.loc[rows.available <= cutoff]
        .sort_values("available", kind="stable")
        .drop_duplicates(keys, keep="last")
    )


def fetch_file(args):
    root, rel, offline = args
    f = root / "raw" / SOURCE / rel
    url = URL + "/" + rel
    if not f.exists():
        if offline:
            raise FileNotFoundError(f"缺少离线文件 {rel}")
        from .center_rights import require
        require(("lean",),"free","automated","training","factor","validation")
        with requests.Session() as client:
            client.mount(
                "https://",
                HTTPAdapter(
                    max_retries=Retry(
                        total=3,
                        backoff_factor=0.5,
                        status_forcelist=[429, 500, 502, 503, 504],
                    )
                ),
            )
            resp = client.get(url, timeout=(10, 45))
            resp.raise_for_status()
            raw = resp.content
            if rel.endswith(".zip"):
                if not zipfile.is_zipfile(io.BytesIO(raw)):
                    raise ValueError(f"无效压缩文件 {rel}")
            elif not raw[:8].isdigit():
                raise ValueError(f"无效因子数据 {rel}")
            atomic(f, raw)
    raw = f.read_bytes()
    return rel, dict(
        url=url,
        bytes=len(raw),
        sha256=digest(raw),
        ingested_at=datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).isoformat(),
    )


def lean_symbol(base, sym):
    ticker = sym.lower()
    with zipfile.ZipFile(base / "daily" / (ticker + ".zip")) as archive:
        info = archive.getinfo(ticker + ".csv")
        if info.file_size > 4_000_000:
            raise ValueError("超出样本大小限制")
        df = pd.read_csv(
            io.BytesIO(archive.read(info)), header=None, names=["date", *COLS[:5]]
        )
    df.index = pd.to_datetime(df.pop("date"), format="%Y%m%d %H:%M")
    for k in COLS[:4]:
        df[k] = df[k].astype(float) / 10000
    df["split"], df["dividend"] = 1.0, 0.0
    factors = pd.read_csv(
        base / "factor_files" / (ticker + ".csv"),
        header=None,
        names=["date", "factor", "split", "ref"],
        dtype={"date": str},
    )
    dates = pd.to_datetime(factors.date, format="%Y%m%d")
    # Adjacent factor ratios cancel future events. Effective session follows the row date.
    for i in range(1, len(factors) - 1):
        prev = dates.iloc[i]
        if not pd.Timestamp(START) <= prev < pd.Timestamp(END):
            continue
        j = df.index.get_loc(prev)
        if j + 1 >= len(df):
            continue
        a, b = factors.iloc[i], factors.iloc[i + 1]
        # LEAN stores rounded factors (e.g. 0.25 / 0.0357143). Keep
        # genuine non-integer splits unsupported and fail validation.
        multiplier = b.split / a.split
        if abs(multiplier - round(multiplier)) < 1e-5:
            multiplier = round(multiplier)
        df.loc[df.index[j + 1], "split"] = multiplier
        df.loc[df.index[j + 1], "dividend"] = round(
            a.ref * (1 - a.factor / b.factor), 4
        )
    df = df.loc[START:END].copy()
    df["symbol"] = sym
    return df.rename_axis("date").reset_index()


TIME_FIELDS = ("event_at", "published_at", "available_at", "ingested_at", "received_at", "revised_at")


def symbol_axis(symbols):
    names = sorted(set(symbols) - {room_context.get().benchmark})
    if len(names) < 3 or room_context.get().benchmark not in symbols:
        raise ValueError(f"需要三只以上股票与 {room_context.get().benchmark} 基准")
    return names + [room_context.get().benchmark]


def visible_rows(data, cal):
    # Each daily bar is frozen at its own decision cutoff. Late corrections
    # stay in the raw archive and cannot revise prior decisions.
    closes = data.date.map(cal.close)
    cutoff = closes + pd.Timedelta(minutes=5)
    if closes.isna().any():
        raise ValueError("存在非交易日或非零时分秒")
    for field in TIME_FIELDS:
        if field not in data:
            continue
        series = data[field]
        if (
            not isinstance(series.dtype, pd.DatetimeTZDtype)
            and not series.astype(str)
            .str.contains(r"(?:Z|[+-]\d\d:?\d\d)$", na=False)
            .all()
        ):
            raise ValueError(f"{field} 必须带时区")
        data[field] = pd.to_datetime(series, utc=True, format="mixed", errors="raise")
        if data[field].isna().any() or (data[field] < closes).any():
            raise ValueError(f"{field} 不得缺失或早于收盘")
    recorded = [f for f in TIME_FIELDS if f in data]
    data["available_at"] = data[recorded].max(axis=1) if recorded else cutoff
    keys = ["date", "symbol"]
    if data.duplicated([*keys, "available_at"]).any():
        raise ValueError("同一时点存在冲突行情")
    visible = (
        data.loc[eligible(data.available_at, cutoff)]
        .sort_values("available_at", kind="stable")
        .drop_duplicates(keys, keep="last")
    )
    if len(visible) != len(data.drop_duplicates(keys)):
        raise ValueError("收盘后五分钟仍无可见版本，禁止提前使用")
    return visible.copy()


def validate(raw):
    extras = [k for k in (*TIME_FIELDS, "revision", "pay_date", "member") if k in raw]
    data = raw[["date", "symbol", *COLS, *extras]].copy().reset_index(drop=True)
    data["date"] = pd.to_datetime(data.date, errors="raise")
    if data.empty or data.date.isna().any() or data.date.dt.tz is not None:
        raise ValueError("空批次或交易日期无效")
    data["symbol"] = data.symbol.astype("string")
    if not data.symbol.str.fullmatch(room_context.get().pattern, na=False).all():
        raise ValueError("标的代码无效")
    cal = sessions(data.date.min(), data.date.max())
    data = visible_rows(data, cal)
    if "member" in data:
        if not data.member.isin([True, False]).all():
            raise ValueError("成分标志必须为布尔值")
        data["member"] = data.member.astype(bool)
    if "pay_date" in data:
        pay = pd.to_datetime(data.pay_date, errors="raise")
        if (pay < data.date).any():
            raise ValueError("派息日早于除息日")
        data["pay_date"] = pay.dt.strftime("%Y-%m-%d").fillna("")
    data[COLS] = data[COLS].astype(float)
    if (
        not np.isfinite(data[COLS]).all().all()
        or (data[COLS[:6]] <= 0).any().any()
        or (data.dividend < 0).any()
    ):
        raise ValueError("缺少价格、非正量价或公司行动无效")
    if (
        (data.high < data[["open", "close", "low"]].max(axis=1))
        | (data.low > data[["open", "close", "high"]].min(axis=1))
    ).any():
        raise ValueError("OHLC 关系无效")
    if (data.split != data.split.round()).any():
        raise ValueError("仅支持整数正向拆股")
    symbol_axis(data.symbol.unique())
    for s, g in data.groupby("symbol"):
        idx = pd.DatetimeIndex(g.date.sort_values())
        if not idx.equals(cal.index):
            raise ValueError(
                f"{s} 会话缺失或多余 {cal.index.symmetric_difference(idx)[:6].tolist()}"
            )
    return data.sort_values(["date", "symbol"]).reset_index(drop=True)


def snapshot(root, local=None, offline=False, *, feed=None, dataset=None):
    if local is not None:
        local = Path(local)
        if (
            local.name == "bars.parquet"
            and local.parent.parent == root / "snapshots"
            and len(local.parent.name) == 20
            and all(c in "0123456789abcdef" for c in local.parent.name)
        ):
            return reopen(root, local.parent.name)
        buf = local.read_bytes()
        raw = (
            pd.read_parquet(io.BytesIO(buf))
            if local.suffix.lower() == ".parquet"
            else pd.read_csv(io.BytesIO(buf),dtype={"symbol":str})
        )
        files = {local.name: dict(sha256=digest(buf), bytes=len(buf))}
        source = "本地导入 · 自备未复权日线及除权除息记录"
        if local.parent.parent == root / "imports":
            declaration = load(local.parent / "source.json")
            if declaration["sha256"] != digest(buf):
                raise ValueError("登记文件已变更")
            files[local.name]["declaration"] = declaration
            source = "用户登记 · " + declaration["source"]
        if local.parent.parent == root / "research-inputs":
            archive = local.parent.name
            source = f"SP500-data 历史归档 {archive} · 拆股前原始量价 · 按日成分约束"
            files[local.name]["archive"] = archive
        atomic(root / "raw" / "local" / digest(buf) / local.name, buf)
    else:
        if room_context.get().market!="US":
            raise ValueError("当前市场请先导入对应市场的日线快照")
        rels = [
            p
            for s in SYMBOLS
            for p in (
                "daily/" + s.lower() + ".zip",
                "factor_files/" + s.lower() + ".csv",
            )
        ]
        with ThreadPoolExecutor(max_workers=4) as pool:
            files = dict(pool.map(fetch_file, [(root, rel, offline) for rel in rels]))
        raw = pd.concat(
            [lean_symbol(root / "raw" / SOURCE, s) for s in SYMBOLS], ignore_index=True
        )
        source = f"QuantConnect LEAN 示例数据 · {SOURCE[:10]}"
    try:
        data = validate(raw)
    except Exception as exc:
        save(
            root / "quarantine" / (digest(str(files).encode())[:16] + ".json"),
            dict(files=files, error=str(exc), time=utc()),
        )
        raise
    sig = digest(
        data.to_csv(index=False, float_format="%.12g", lineterminator="\n").encode()
    )
    if feed:
        source = (
            "SP500-data · 夜间归档补录"
            if "archive" in feed
            else "本地日线 · " + feed["source"]
        )
    sid = digest(
        (
            ("bars-v2:" if not feed else "daily-v1:" + json.dumps(feed, sort_keys=True))
            + sig
            + str(sorted((k, v["sha256"]) for k, v in files.items()))
        ).encode()
    )[:20]
    if dataset:
        source = ("训练子集 · " + dataset["parent"] if dataset.get("parent")
                  else "研究证据包 · " + " / ".join(dataset["center_sources"]))
        sid = digest((sid+json.dumps(dataset,sort_keys=True)).encode())[:20]
    target = root / "snapshots" / sid
    if not (target / "manifest.json").exists():
        bio = io.BytesIO()
        data.to_parquet(bio, index=False)
        body = bio.getvalue()
        atomic(target / "bars.parquet", body)
        save(
            target / "manifest.json",
            dict(
                snapshot=sid,
                source=source,
                **({"feed": feed} if feed else {}),
                **({"dataset":dataset} if dataset else {}),
                created=utc(),
                rows=len(data),
                start=str(data.date.min().date()),
                end=str(data.date.max().date()),
                symbols=sorted(data.symbol.unique()),
                files=files,
                content=sig,
                sha256=digest(body),
                calendar=room_context.get().exchange,
                availability="逐日冻结于收盘后 5 分钟，优先使用已提供的可见时点",
                time_fields=[f for f in TIME_FIELDS if f in raw],
                axis=symbol_axis(data.symbol.unique()),
                point_in_time="member" in data,
                membership_pit="member" in data,
                received_verified=False,
                forward_eligible=False,
                time_basis="source-timestamps" if any(t in raw for t in ("received_at","ingested_at"))
                else "historical-assumption",
                schema=2,
                quality="完整会话 · 仅研究",
            ),
        )
    return reopen(root, sid)


def reopen(root, sid):
    if len(sid) != 20 or any(c not in "0123456789abcdef" for c in sid):
        raise ValueError("无效快照编号")
    target = root / "snapshots" / sid
    meta = load(target / "manifest.json")
    raw = (target / "bars.parquet").read_bytes()
    if meta["snapshot"] != sid or digest(raw) != meta["sha256"]:
        raise ValueError("快照校验失败")
    return pd.read_parquet(io.BytesIO(raw)), meta


def ratio(a, b, zero=0.5):
    return (a / b.where(b != 0)).mask(b == 0, zero)


def features(data):
    axis = symbol_axis(data.symbol.unique())
    panel = {
        k: data.pivot(index="date", columns="symbol", values=k)
        .sort_index()
        .reindex(columns=axis)
        for k in (*COLS, "member", "pay_date")
        if k in data
    }
    c, o, v = panel["close"], panel["open"], panel["volume"]
    split, div = panel["split"], panel["dividend"]
    previous = c.shift(1) / split
    daily = (c + div) / previous - 1
    tr = (1 + daily.fillna(0)).cumprod()
    volume = v / split.cumprod()
    amount = c * v
    result = {}
    for n in (1, 5, 10, 20, 60, 120):
        result[f"return_{n}"] = tr / tr.shift(n) - 1
    result["dollar_volume"] = np.log1p(amount)
    result["volume_ratio"] = volume.rolling(5).mean() / volume.rolling(20).mean()
    result["avg_amount"] = np.log1p(amount.rolling(20).mean())
    result["illiquidity"] = (daily.abs() / amount * 1e9).rolling(20).mean()
    for n in (5, 20, 60):
        result[f"ma_{n}"] = tr / tr.rolling(n).mean() - 1
    ma = tr.rolling(20).mean()
    result["slope"] = ma / ma.shift(5) - 1
    result["momentum_skip"] = tr.shift(20) / tr.shift(120) - 1
    for n in (5, 20, 60):
        result[f"vol_{n}"] = daily.rolling(n).std()
    result["downside"] = daily.clip(upper=0).pow(2).rolling(20).mean().pow(0.5)
    result["rsi14"] = ratio(
        daily.clip(lower=0).rolling(14).sum(), daily.abs().rolling(14).sum()
    )
    r = np.maximum(panel["high"], previous) - np.minimum(panel["low"], previous)
    result["atr14"] = (r / c).rolling(14).mean()
    floor, cap = tr.rolling(20).min(), tr.rolling(20).max()
    result["channel"] = ratio(tr - floor, cap - floor)
    result["drawdown"] = tr / tr.rolling(60).max() - 1
    universe = [s for s in c.columns if s != room_context.get().benchmark]
    positive = tr[universe] > tr[universe].rolling(50).mean()
    if "member" in panel:
        positive = positive.where(panel["member"][universe])
    breadth = positive.mean(axis=1)
    for k, series in [
        ("market_return", result["return_20"][room_context.get().benchmark]),
        ("market_vol", result["vol_20"][room_context.get().benchmark]),
        ("breadth", breadth),
    ]:
        result[k] = pd.DataFrame({s: series for s in universe})
    matrix = np.stack(
        [a[universe].to_numpy() for a in result.values()], axis=-1
    ).astype("float32")
    # Signal D0, buy D1 open (no D1 dividend), evaluate D20 close.
    label = tr.shift(-HORIZON) / tr.shift(-1) * c.shift(-1) / o.shift(-1) - 1
    return panel, list(result), matrix, label[universe].to_numpy(dtype="float32")
