"""Reconcile V3 corporate-action stops without mutating snapshots or settlement cash."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, asdict
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
from pathlib import Path

import duckdb
import pandas as pd

from . import dynamic, dynamic_data, dynamic_ledger, jobs, trials
from .data import load
from .history import checksum

# Event-specific identities, not a backdated security master. Dates are US local.
SEC = "https://www.sec.gov/Archives/edgar/data/"
OCC = "https://infomemo.theocc.com/infomemos?number="


@dataclass(frozen=True)
class Action:
    symbol: str
    day: str
    cik: str
    cusip: str
    source: str
    identity_source: str
    record: str | None = None
    distribution: str | None = None
    child: str | None = None
    child_cik: str | None = None
    child_cusip: str | None = None
    denominator: int | None = None
    child_source: str | None = None
    cash_usd: str | None = None

    def claim(self, shares, post_record):
        if type(shares) is not int or shares <= 0:
            raise ValueError("无有效在册持股")
        row = dict(
            parent_quantity=shares,
            cash_received_cents=None,
            paid=False,
            spendable_cents=0,
            settlement_ref=None,
            forward_eligible=False,
        )
        if self.cash_usd:
            gross = Decimal(self.cash_usd) * shares
            return dict(
                **row,
                kind="cash_merger",
                remaining=0,
                gross_usd=str(gross),
                receivable_cents=int(
                    (gross * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)
                ),
                missing=["cash_receipt", "withholding_and_rounding"],
            )
        units = Fraction(shares, self.denominator)
        remainder = units - int(units)
        return dict(
            **row,
            kind="spin_off",
            remaining=shares,
            whole=int(units),
            fractional=str(remainder),
            receivable_cents=None,
            missing=(["due_bill"] if post_record else [])
            + (["distribution_credit"] if int(units) else [])
            + (["fraction_sale", "cash_receipt"] if remainder else []),
        )

    def cancel(self, book, j):
        key = f"exit:{self.cusip}:{self.day}"
        if not self.cash_usd or key in book.corporate:
            raise ValueError("注销事件无效或已入账")
        claim = self.claim(book.qty[j], False)
        book.corporate[key] = dict(
            index=j,
            terms=[1, 0, None],
            paid=False,
            amount=claim["receivable_cents"],
            source=self.source,
        )
        book.qty[j] = 0
        return dict(
            day=self.day,
            symbol=self.symbol,
            status="cash_entitlement",
            cusip=self.cusip,
            **claim,
        )


ACTIONS = (
    Action(
        "GE",
        "2024-04-02",
        "0000040545",
        "369604301",
        SEC + "40545/000004054524000088/ge-20240402.htm",
        OCC + "54398",
        "2024-03-19",
        "2024-04-02",
        "GEV",
        "0001996810",
        "36828A101",
        4,
        SEC + "1996810/000119312524084048/d807682dex991.htm",
    ),
    Action(
        "DHR",
        "2023-10-02",
        "0000313616",
        "235851102",
        "https://investors.danaher.com/2023-09-30-Danaher-Corporation-Completes-Separation-of-Veralto-Corporation",
        OCC + "53275",
        "2023-09-13",
        "2023-09-30",
        "VLTO",
        "0001967680",
        "92338C103",
        3,
    ),
    Action(
        "BWA",
        "2023-07-05",
        "0000908255",
        "099724106",
        SEC + "908255/000090825524000007/bwa-20231231.htm",
        OCC + "52717",
        "2023-06-23",
        "2023-07-03",
        "PHIN",
        "0001968915",
        "71880K101",
        5,
        SEC + "1968915/000110465923079187/tm2320424d1_8k.htm",
    ),
    Action(
        "CTVA",
        "2026-10-01",
        "0001755672",
        "22052L104",
        SEC + "2128626/000119312526409909/d115079d8k.htm",
        SEC + "1755672/000201238326003969/xslSCHEDULE_13G_X02/primary_doc.xml",
        "2026-09-24",
        "2026-10-01",
        "VYLR",
        "0002128626",
        "92892R108",
        1,
        SEC + "1424212/000094040026051155/primary_doc.xml",
    ),
    Action(
        "WBD",
        "2026-10-06",
        "0001437107",
        "934423104",
        SEC + "1437107/000119312526415055/d200872d8k.htm",
        SEC + "1437107/000210011926001220/xslSCHEDULE_13G_X02/primary_doc.xml",
        cash_usd="31.01666668",
    ),
)
SNAPSHOT = "90aebdc6efb550d21a4a"


def quote(db, symbol, day):
    if not symbol or not day:
        return None
    rows = db.execute(
        """SELECT source,open,close,volume,stock_splits FROM bars
                        WHERE ticker=? AND date=?""",
        [symbol, day],
    ).fetchall()
    if not rows:
        return None
    if len(rows) != 1 or any(not pd.notna(v) or v <= 0 for v in rows[0][1:4]):
        raise ValueError("行情缺失或重复")
    source, opening, close, volume, factor = rows[0]
    return dict(
        symbol=symbol,
        day=day,
        source=source,
        vendor_open=opening,
        vendor_close=close,
        volume=volume,
        factor=factor,
        execution_price=None,
    )


def event_record(db, a, dates):
    exits = db.execute(
        """SELECT "end" FROM members WHERE ticker=? AND start<=?
            AND ("end" IS NULL OR "end">=?)""",
        [a.symbol, a.day, a.day],
    ).fetchall()
    if len(exits) != 1:
        raise ValueError("成分时段不能唯一定位")
    end = exits[0][0]
    end = str(end.date()) if end else None
    prev = str(dates[dates.get_loc(end) - 1].date()) if end else None
    bar = quote(db, a.symbol, a.day)
    if a.cash_usd:
        if bar or end != a.day:
            raise ValueError("现金注销与行情或成员退出日期不符")
    elif not bar or bar["source"] != "yahoo" or bar["factor"] % 1 == 0:
        raise ValueError("待核调整因子与归档不符")
    return dict(
        **asdict(a),
        security_class="Series A" if a.symbol == "WBD" else "common",
        identity_scope="event_only",
        parent_bar=bar,
        child_bar=quote(db, a.child, a.day),
        index_end_exclusive=end,
        prior_to_exit=quote(db, a.symbol, prev),
        exit_quote=quote(db, a.symbol, end),
    )


def reconcile(root):
    base = root / dynamic.VERSION
    summary = dynamic.read_summary(base)
    if (
        summary.get("snapshot") != SNAPSHOT
        or checksum(base / "checksums.json") != summary["artifacts_sha256"]
    ):
        raise ValueError("必须使用已封存的 V3 历史账本")
    if trials.protected(summary["source_start"], summary["end"]):
        raise ValueError("影子观察日期不可用于复盘")
    manifest = load(base / "checksums.json")
    meta = load(root / "history" / SNAPSHOT / "manifest.json")
    p = dynamic_data.archive(root, meta)
    m = dynamic_data.samples(p)
    cache = root / "raw/history" / meta["raw_cache"]
    with duckdb.connect(config={"threads": 2}) as db:
        db.from_parquet(str(cache / "prices.parquet")).create_view("bars")
        db.from_parquet(str(cache / "membership_intervals.parquet")).create_view(
            "members"
        )
        events = {a.symbol: event_record(db, a, p.dates) for a in ACTIONS}
    claims = {}
    supplement = None
    n = len(p.dates)
    for size in dynamic.SIZES:
        active = m.pool(size)
        for phase, start, stop in (
            ("backtest", n - 882, n - 126),
            ("paper", n - 126, n),
        ):
            key = f"{size or 'all'}/{phase}-equal.json"
            if checksum(base / key) != manifest[key]:
                raise ValueError("原始账本校验失败")
            old = load(base / key)
            if old["complete"]:
                continue
            day, symbol, _ = old["blocked"].split(" ", 2)
            if old != dynamic_ledger.replay(p, m, start, stop, active):
                raise ValueError("不能复现原中断位置")
            a = next(x for x in ACTIONS if (x.day, x.symbol) == (day, symbol))
            trades = [
                e
                for e in old["events"]
                if e.get("symbol") == symbol and e.get("quantity")
            ]
            shares = old["positions"][symbol]
            if not trades or shares != sum(e["quantity"] for e in trades):
                raise ValueError("无法按成交验证股数")
            due = bool(a.record and any(e["day"] > a.record for e in trades))
            claims[key] = dict(
                symbol=symbol,
                day=day,
                cusip=a.cusip,
                last_trade=trades[-1]["day"],
                ledger_sha256=manifest[key],
                **a.claim(shares, due),
            )
            if a.cash_usd:
                supplement = dynamic_ledger.replay(
                    p, m, start, stop, active, cash_exit=a
                )
                for field in ("dates", "nav_cents", "events", "held_outside_pool"):
                    if old[field] != supplement[field][: len(old[field])]:
                        raise ValueError("事件前历史被改变")
                if (
                    symbol in supplement["positions"]
                    or sum(
                        e.get("status") == "cash_entitlement"
                        for e in supplement["events"]
                    )
                    != 1
                ):
                    raise ValueError("未唯一确认注销应收")
    if not supplement or {x["symbol"] for x in claims.values()} != set(events):
        raise ValueError("归档缺少待核对的事件")
    return dict(
        snapshot=SNAPSHOT,
        original=summary["artifacts_sha256"],
        events=events,
        claims=claims,
        cash_exit_sensitivity=supplement,
        settlement_verified=False,
        forward_eligible=False,
        historical_independent=False,
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("output", type=Path)
    cli.add_argument("--verify", action="store_true")
    args = cli.parse_args()
    jobs.check_mode()
    report = reconcile(jobs.data_root())
    if args.verify:
        if report != load(args.output):
            raise ValueError("补充账本复核不符")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf8") as f:
            import json

            json.dump(report, f, ensure_ascii=False, allow_nan=False, sort_keys=True)
    q = report["cash_exit_sensitivity"]
    print(
        "claims",
        len(report["claims"]),
        "WBD",
        len(q["dates"]),
        q["blocked"],
        q["net_return"],
    )
