"""Effective-dated corporate actions from the existing collector and isolated replay."""

from fractions import Fraction
from datetime import date
import re
from . import rooms

from .data import digest
from .jobs import sql
from .sim_ledger import dividend_cents
from .strategy_rules import encode


def index(db, rows, received):
    for r in rows:
        symbol = str(r.get("symbol") or r.get("old_symbol") or "").upper()
        if not re.fullmatch(rooms.current.get().pattern, symbol):
            continue
        kind = r.get("action_type")
        day = r.get("ex_date") or r.get("effective_date") or r.get("process_date")
        if not day:
            continue
        try:
            effective = date.fromisoformat(str(day)[:10]).isoformat()
        except ValueError:
            continue
        uid = str(r.get("id") or digest(encode([symbol, kind, effective]).encode()))
        terms = dict(kind=kind, effective=effective)
        for k in (
            "new_rate",
            "old_rate",
            "rate",
            "cash",
            "pay_date",
            "new_symbol",
            "cusip",
        ):
            if r.get(k) is not None:
                terms[k] = str(r[k])
        body = encode(terms)
        sql(
            db,
            "INSERT INTO sim_actions VALUES(?,?,?,?,?,?) ON CONFLICT(source_id,revision) DO NOTHING",
            (uid, digest(body.encode()), symbol, effective, received, body),
        )


def quarantine(engine, s, reason):
    b = engine.b
    for o in list(b["orders"].values()):
        if o["symbol"] == s:
            engine.cancel(o, reason)
    if s not in b.setdefault("suspended", {}):
        b["suspended"][s] = reason
        engine.log("HALT", s, reason=reason)
    if s in b["positions"] and b["status"] == "NORMAL":
        engine.restrict("RESTRICTED", reason)


def split(engine, s, ratio, source_id):
    b = engine.b
    ratio = Fraction(ratio)
    if ratio <= 0:
        raise ValueError("公司行动比例无效")
    for o in list(b["orders"].values()):
        if o["symbol"] == s:
            engine.cancel(o, "拆合股调整")
    b["quotes"].pop(s, None)
    b["signals"].pop(s, None)
    p = b["positions"].get(s)
    if not p:
        return
    if any((v["qty"] * ratio).denominator != 1 for v in p["lots"]):
        quarantine(engine, s, "零碎股等待可核定对价")
        return
    p["qty"] = int(p["qty"] * ratio)
    for v in p["lots"]:
        v["qty"] = int(v["qty"] * ratio)
    for k in ("mark", "high", "low", "floor", "take"):
        if p[k]:
            p[k] = max(1, round(p[k] / ratio))
    engine.log(
        "SPLIT",
        s,
        ratio=str(ratio),
        held=p["qty"],
        source_id=source_id,
        floor=p["floor"],
        take=p["take"],
        basis=p["basis"],
    )


def dividend(engine, s, per_share, source_id, pay_date=None):
    b = engine.b
    if s not in b["positions"] or source_id in b.setdefault("dividends", {}):
        return
    amount = dividend_cents(b["positions"][s]["qty"], per_share)
    if amount <= 0:
        return
    if pay_date:
        pay_date = date.fromisoformat(pay_date[:10]).isoformat()
    b["credit"] += amount
    b["dividends"][source_id] = dict(
        symbol=s, amount=amount, pay_date=pay_date, paid=False
    )
    engine.log(
        "DIVIDEND_RECEIVABLE", s, amount=amount, source_id=source_id, pay_date=pay_date
    )


def pay(engine):
    b = engine.b
    for key, item in b.get("dividends", {}).items():
        if item["pay_date"] and not item["paid"] and item["pay_date"] <= b["day"]:
            item["paid"] = True
            b["credit"] -= item["amount"]
            b["realized"] += item["amount"]
            b["paid_dividends"] = b.get("paid_dividends", 0) + item["amount"]
            engine.cash("DIVIDEND_PAID", item["amount"], item["symbol"], source_id=key)


def apply(db, engine):
    import json
    from .sim_engine import date_at, millis

    b = engine.b
    first = b.setdefault("action_start", b["day"])
    symbols = (
        set(b["positions"])
        | set(b["watch"])
        | {v["symbol"] for v in b["orders"].values()}
    )
    if not symbols:
        pay(engine)
        return
    marks = ",".join("?" for _ in symbols)
    rows = sql(
        db,
        f"""SELECT * FROM sim_actions WHERE symbol IN ({marks}) AND effective BETWEEN ? AND ?
            ORDER BY effective,received,source_id""",
        (*sorted(symbols), first, b["day"]),
    )
    applied = b.setdefault("applied_actions", {})
    for row in rows:
        if millis(row["received"]) > b["clock"]:
            continue
        s, uid = row["symbol"], row["source_id"]
        if applied.get(uid) == row["revision"]:
            continue
        t = json.loads(row["body"])
        kind = t["kind"]
        p = b["positions"].get(s)
        if uid in applied:
            quarantine(engine, s, "公司行动存在修订，暂停待核对")
            continue
        applied[uid] = row["revision"]
        if p and (
            date_at(p["marked"]) >= row["effective"] or b["day"] > row["effective"]
        ):
            quarantine(engine, s, "公司行动晚到，需复核除权日持仓")
            continue
        if (
            t.get("cusip")
            and b.setdefault("identities", {}).setdefault(s, t["cusip"]) != t["cusip"]
        ):
            quarantine(engine, s, "证券标识变更，禁止复用旧代码")
            continue
        try:
            if kind in {"forward_splits", "reverse_splits", "stock_dividends"}:
                ratio = (
                    Fraction(t["new_rate"]) / Fraction(t["old_rate"])
                    if kind != "stock_dividends"
                    else 1 + Fraction(t["rate"])
                )
                split(engine, s, ratio, uid)
            elif kind == "cash_dividends":
                dividend(engine, s, t.get("rate") or t["cash"], uid, t.get("pay_date"))
            elif kind == "name_changes" and re.fullmatch(
                rooms.current.get().pattern, t.get("new_symbol", "")
            ):
                new = t["new_symbol"]
                if new in symbols or new in b.get("suspended", {}):
                    quarantine(engine, s, "新证券代码冲突")
                    continue
                for o in list(b["orders"].values()):
                    if o["symbol"] == s:
                        engine.cancel(o, "证券更名")
                if p:
                    b["positions"][new] = b["positions"].pop(s)
                b["watch"] = [new if x == s else x for x in b["watch"]]
                b["signals"].pop(s, None)
                b["quotes"].pop(s, None)
                b.setdefault("suspended", {})[s] = "原证券已更名"
                engine.log("RENAME", s, new_symbol=new, source_id=uid)
            else:
                quarantine(engine, s, "公司行动或退市对价待核定")
        except (ValueError, KeyError, ArithmeticError):
            quarantine(engine, s, "公司行动条款不完整")
    pay(engine)
