"""Point-in-time research panel from serial BaoStock receipts and CSI300 intervals."""

from datetime import datetime, timezone, date
import json
import math
import re

import pandas as pd

from . import center_rights, data, jobs, rooms

START, END = "2016-01-04", "2026-09-30"
INDEX_SHA = "807824f7ac06b6694115a40937b9e33ed68f3a29e6c7dc0e11b9dad4a0a34919"
SOURCES = ["baostock_cn", "qlib_csi300"]
FIELDS = "date,code,open,high,low,close,volume,tradestatus,adjustflag"


def memberships(raw, days):
    if data.digest(raw) != INDEX_SHA:
        raise ValueError("沪深300成分版本不符")
    by_day = {d: set() for d in days}
    for line in raw.decode().splitlines():
        ticker, start, end = line.split("\t")
        symbol, _ = ticker.split(".")
        for day, members in by_day.items():
            if start <= day <= end:
                if symbol in members:
                    raise ValueError("成分区间重叠")
                members.add(symbol)
    if any(len(m) != 300 for m in by_day.values()):
        raise ValueError("沪深300历史成分覆盖不足")
    return by_day


def actions(symbol, days, bars, prior, factors, records):
    """Only cash distributions. Never infer missing events from adjusted prices."""
    events = {}
    for row in records:
        ex = row["dividOperateDate"]
        if ex > END:
            continue
        pay = row["dividPayDate"]
        notice = row["dividPlanDate"]
        for d in (ex, pay, notice):
            date.fromisoformat(d)
        if (
            not notice <= ex <= pay
            or ex not in bars
            or any(
                float(row[k] or 0) != 0
                for k in ("dividStocksPs", "dividReserveToStockPs")
            )
        ):
            raise ValueError("派息日期不完整或存在非现金行动")
        # Fund distributions use the provider's per-unit cash field.
        amount = float(
            row["dividCashPsAfterTax" if symbol == "510300" else "dividCashPsBeforeTax"]
        )
        event = (amount, pay)
        if (
            not math.isfinite(amount)
            or amount <= 0
            or events.setdefault(ex, event) != event
        ):
            raise ValueError("每股派息金额或日期冲突")
    if not prior or not events:
        raise ValueError("缺少可交叉核验的行动记录")
    last = max(prior, key=lambda r: r["dividOperateDate"])
    previous = float(last["backAdjustFactor"])
    changes = set()
    seen = set()
    for item in sorted(factors, key=lambda r: r["dividOperateDate"]):
        ex = item["dividOperateDate"]
        factor = float(item["backAdjustFactor"])
        if (
            ex in seen
            or ex not in bars
            or not all(math.isfinite(x) and x > 0 for x in (factor, previous))
        ):
            raise ValueError("复权因子异常")
        seen.add(ex)
        if factor == previous:
            continue
        if ex not in events or ex == days[0]:
            raise ValueError("复权变化无对应分红")
        close = float(bars[days[days.index(ex) - 1]]["close"])
        # Half a tick plus rounding of both published cumulative factors.
        tolerance = (0.0005 if symbol == "510300" else 0.005) + close * 0.000011 / min(
            factor, previous
        )
        if abs(close * (1 - previous / factor) - events[ex][0]) > tolerance:
            raise ValueError("现金分红与除权因子不符")
        previous = factor
        changes.add(ex)
    if changes != set(events):
        raise ValueError("分红与复权变化日期不符")
    return events


def series(files, symbol, members):
    code = ("sz." if symbol.startswith("0") else "sh.") + symbol

    def query(key, method, *args, **kwargs):
        doc = json.loads(files[f"{symbol}-{key}.json"])
        received = datetime.fromisoformat(doc["received"])
        if (
            received.tzinfo is None
            or received > datetime.now(timezone.utc)
            or received.date() <= date.fromisoformat(END)
            or doc["method"] != "query_" + method
            or doc["args"] != [code, *args]
            or doc["kwargs"] != kwargs
            or any(r["code"] != code for r in doc["rows"])
        ):
            raise ValueError("原始回执与请求不一致")
        return doc["rows"]

    days = list(members)
    rows = query(
        "bars",
        "history_k_data_plus",
        FIELDS,
        start_date=START,
        end_date=END,
        frequency="d",
        adjustflag="3",
    )
    if [r["date"] for r in rows] != days or any(
        r["tradestatus"] != "1" or r["adjustflag"] != "3" or int(r["volume"]) <= 0
        for r in rows
    ):
        raise ValueError("缺少连续未复权交易日或包含停牌")
    records = []
    for year in range(2016, 2027):
        records.extend(query(str(year), "dividend_data", str(year), "operate"))
    events = actions(
        symbol,
        days,
        {r["date"]: r for r in rows},
        query("prior", "adjust_factor", "2005-01-01", "2016-01-03"),
        query("adjust", "adjust_factor", START, END),
        records,
    )
    frame = pd.DataFrame(rows)[
        ["date", "open", "high", "low", "close", "volume"]
    ].copy()
    frame["symbol"] = symbol
    frame["member"] = [symbol in members[d] for d in days]
    if symbol != "510300" and not frame.member.any():
        raise ValueError("不在历史成分内")
    frame["split"] = 1
    frame["dividend"] = [events[d][0] if d in events else 0 for d in days]
    frame["pay_date"] = [events[d][1] if d in events else "" for d in days]
    return frame


def ingest(files):
    if rooms.current.get().market != "CN":
        raise ValueError("市场不匹配")
    center_rights.require(
        SOURCES, "automated", "training", "factor", "validation", "backtest"
    )
    days = data.sessions(START, END).index.strftime("%Y-%m-%d").tolist()
    members = memberships(files["csi300.txt"], days)
    symbols = sorted(
        {key[:6] for key in files if re.fullmatch(r"\d{6}-bars\.json", key)}
    )
    selected = []
    excluded = {}
    for symbol in symbols:
        try:
            selected.append(series(files, symbol, members))
        except ValueError as exc:
            excluded[symbol] = str(exc)
    if (
        len(selected) < 4
        or len(selected) > 32
        or "510300" in excluded
        or "510300" not in symbols
    ):
        raise ValueError(f"合格证券不足、超限或缺少基准 {excluded}")
    frame = pd.concat(selected, ignore_index=True)
    data.validate(frame)
    from . import runtime_control

    if not runtime_control.active("data"):
        raise ValueError("数据采集已暂停")
    root = jobs.data_root()
    evidence = {
        k: data.digest(v)
        for k, v in files.items()
        if k == "csi300.txt"
        or re.fullmatch(r"\d{6}-(?:bars|prior|adjust|20\d\d)\.json", k)
    }
    folder = root / "formal-cn"
    for k, sha in evidence.items():
        path = folder / sha
        if path.exists():
            if data.digest(path.read_bytes()) != sha:
                raise ValueError("原始证据摘要不符")
        else:
            data.atomic(path, files[k])
    payload = frame.to_parquet(index=False)
    path = folder / (data.digest(payload) + ".parquet")
    data.atomic(path, payload)
    lineage = dict(
        center_sources=SOURCES,
        receipts=evidence,
        excluded=excluded,
        distributions=int((frame.dividend > 0).sum()),
        changes=int(frame.groupby("symbol").member.nunique().gt(1).sum()),
        universe="CSI300 published intervals · coverage-filtered subset",
        historical_only=True,
    )
    _, meta = data.snapshot(root, path, True, dataset=lineage)
    return dict(
        snapshot=meta["snapshot"],
        symbols=meta["symbols"],
        days=len(days),
        distributions=lineage["distributions"],
        changes=lineage["changes"],
        excluded=excluded,
    )


def verify(root, meta):
    lineage = meta["dataset"]
    receipts = lineage.get("receipts")
    if (
        not isinstance(receipts, dict)
        or receipts.get("csi300.txt") != INDEX_SHA
        or lineage.get("center_sources") != SOURCES
        or lineage.get("historical_only") is not True
        or meta.get("forward_eligible") is not False
    ):
        raise ValueError("研究快照来源或用途不符")
    required = {
        f"{symbol}-{key}.json"
        for symbol in meta["symbols"]
        for key in ("bars", "prior", "adjust", *range(2016, 2027))
    }
    if not required.issubset(receipts):
        raise ValueError("研究快照缺少原始证据")
    signature = data.digest(
        (
            "bars-v2:"
            + meta["content"]
            + str(sorted((k, v["sha256"]) for k, v in meta["files"].items()))
        ).encode()
    )[:20]
    if (
        data.digest((signature + json.dumps(lineage, sort_keys=True)).encode())[:20]
        != meta["snapshot"]
    ):
        raise ValueError("研究证据清单与快照编号不符")
    try:
        for sha in receipts.values():
            if (
                not isinstance(sha, str)
                or not re.fullmatch("[0-9a-f]{64}", sha)
                or data.digest((root / "formal-cn" / sha).read_bytes()) != sha
            ):
                raise ValueError("研究原始记录摘要不符")
    except OSError as exc:
        raise ValueError("研究原始记录不可用") from exc
