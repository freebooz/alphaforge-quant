"""Optional, independent Alpaca Paper control. No live host or fallback transport.
Opt in with a specific local manual account and an empty dedicated cash paper account.
Only one active DAY limit at a time. Broker receipts never settle the local ledger.
"""

import asyncio
import json
import logging
import os
import time
from decimal import Decimal
from uuid import UUID
import requests

from . import jobs
from .jobs import sql
from .data import digest, utc
from .sim_store import PAPER, guard, lock, read, reconcile
from .sim_engine import is_open, TTL
from .strategy_rules import encode

LOG = logging.getLogger(__name__)
DONE = {"filled", "canceled", "expired", "rejected", "BLOCKED"}


def setup():
    guard()
    account = os.getenv("AFQ_PAPER_COMPARE_ACCOUNT")
    if not account:
        return None
    broker = str(UUID(os.environ["ALPACA_PAPER_ACCOUNT_ID"]))
    if not all(os.getenv(k) for k in ("ALPACA_PAPER_KEY", "ALPACA_PAPER_SECRET")):
        raise ValueError("模拟券商独立凭据不完整")
    return account, broker


def api(method, path, **kwargs):
    guard()
    with requests.Session() as session:
        session.trust_env = False
        response = session.request(
            method,
            PAPER + "/v2/" + path,
            headers={
                "APCA-API-KEY-ID": os.environ["ALPACA_PAPER_KEY"],
                "APCA-API-SECRET-KEY": os.environ["ALPACA_PAPER_SECRET"],
            },
            timeout=(2, 4),
            allow_redirects=False,
            **kwargs,
        )
        if not 200 <= response.status_code < 300:
            raise ValueError("模拟券商没有确认请求")
        return response.json() if response.content else {}


def stage(db, b, order):
    if b["id"] != os.getenv("AFQ_PAPER_COMPARE_ACCOUNT") or b["mode"] != "manual":
        return
    if order["kind"] != "limit" or order["tif"] != "DAY":
        return
    _, broker = setup()
    sql(
        db,
        "INSERT INTO sim_broker VALUES(?,?,?,?,?,?,?)",
        (order["id"], b["id"], broker, "QUEUED", encode(order), "{}", utc()),
    )


def account_check(broker):
    account = api("GET", "account")
    if (
        account.get("id") != broker
        or account.get("status") != "ACTIVE"
        or account.get("currency") != "USD"
        or str(account.get("multiplier")) != "1"
        or any(
            account.get(k, True)
            for k in ("trading_blocked", "account_blocked", "shorting_enabled")
        )
    ):
        raise ValueError("外部模拟账户身份、现金模式或交易权限不符")
    return account


def _changed(db, account):
    from .sim_bus import publish

    publish(db, account, "execution", "risk", "broker")


def record(row, receipt):
    ticket = json.loads(row["ticket"])
    if (
        receipt["client_order_id"] != row["client_id"]
        or receipt["symbol"] != ticket["symbol"]
        or receipt["side"] != ("buy" if ticket["buy"] else "sell")
        or Decimal(str(receipt["qty"])) != ticket["qty"]
        or not 0 <= Decimal(str(receipt["filled_qty"])) <= ticket["qty"]
    ):
        raise ValueError("模拟订单回报不匹配")
    UUID(receipt["id"])
    body = encode(
        {
            k: receipt.get(k)
            for k in (
                "id",
                "status",
                "filled_qty",
                "filled_avg_price",
                "filled_at",
                "updated_at",
                "submitted_at",
                "canceled_at",
                "expired_at",
                "symbol",
                "side",
            )
        }
    )
    with jobs.connect() as db:
        if not sql(
            db,
            "INSERT INTO sim_broker_reports VALUES(?,?,?,?) ON CONFLICT(client_id,version) DO NOTHING",
            (row["client_id"], digest(body.encode()), body, utc()),
        ).rowcount:
            return
        old = sql(
            db, "SELECT * FROM sim_broker WHERE client_id=?", (row["client_id"],)
        ).fetchone()
        prior = json.loads(old["receipt"])
        if old["status"] in DONE or Decimal(str(prior.get("filled_qty", 0))) > Decimal(
            str(receipt["filled_qty"])
        ):
            return
        sql(
            db,
            "UPDATE sim_broker SET status=?,receipt=?,changed=? WHERE client_id=?",
            (receipt["status"], body, utc(), row["client_id"]),
        )
        _changed(db, old["account"])


def run_once():
    from .trading_control import effective, permits
    local, broker = setup()
    with jobs.connect() as db:
        rows = sql(
            db,
            "SELECT * FROM sim_broker WHERE account=? AND broker=? AND status NOT IN ('filled','canceled','expired','rejected','BLOCKED') ORDER BY changed",
            (local, broker),
        ).fetchall()
    if not rows:
        return
    account = account_check(broker)
    row = next((v for v in rows if v["status"] != "QUEUED"), rows[0])
    client = row["client_id"]
    ticket = json.loads(row["ticket"])
    if row["status"] == "QUEUED":
        positions = api("GET", "positions")
        pending = api("GET", "orders", params={"status": "open"})
        with jobs.connect() as db:
            stop = lock(db)
            b = read(
                sql(db, "SELECT * FROM sim_accounts WHERE id=?", (local,)).fetchone()
            )
            reconcile(db, b)
            now = int(time.time() * 1000)
            valid = (
                permits(effective(db, b, stop), ticket["buy"])
                and not stop["frozen"]
                and b["status"] == "NORMAL"
                and not pending
                and b["mode"] == "manual"
                and is_open(now)
                and 0 <= now - ticket["submitted"] <= TTL
                and b["orders"].get(client) == ticket
                and ticket["kind"] == "limit"
                and ticket["tif"] == "DAY"
                and not b["quotes"][ticket["symbol"]].get("halted")
            )
            # Limit the comparison sleeve to a single position, funded by broker cash.
            if ticket["buy"]:
                valid = (
                    valid
                    and not positions
                    and ticket["reserve"] <= Decimal(account["cash"]) * 10
                )
            else:
                valid = valid and any(
                    p["symbol"] == ticket["symbol"]
                    and Decimal(p["qty_available"]) >= ticket["qty"]
                    for p in positions
                )
            # Commit UNKNOWN before transport. A crash or timeout only permits a lookup.
            changed = sql(
                db,
                "UPDATE sim_broker SET status=?,changed=? WHERE client_id=? AND status='QUEUED'",
                ("UNKNOWN" if valid else "BLOCKED", utc(), client),
            ).rowcount
            if changed:
                _changed(db, local)
        if not changed or not valid:
            return
        # UNKNOWN was committed before I/O. Recheck under the stop lock to
        # serialize an in-flight send against cancellation or emergency freeze.
        with jobs.connect() as db:
            stop = lock(db)
            b = read(sql(db, "SELECT * FROM sim_accounts WHERE id=?", (local,)).fetchone())
            if (not permits(effective(db, b, stop), ticket["buy"])
                    or b["orders"].get(client) != ticket or b["status"] != "NORMAL"
                    or not 0 <= int(time.time()*1000)-ticket["submitted"] <= TTL):
                sql(db, """UPDATE sim_broker SET status='BLOCKED',changed=?
                           WHERE client_id=? AND status='UNKNOWN'""", (utc(),client))
                _changed(db, local)
                return
            receipt = api(
                "POST",
                "orders",
                json=dict(
                    symbol=ticket["symbol"],
                    client_order_id=client,
                    side="buy" if ticket["buy"] else "sell",
                    qty=str(ticket["qty"]),
                    type="limit",
                    time_in_force="day",
                    limit_price=f"{ticket['limit'] / 100:.2f}",
                ),
            )
    else:
        receipt = api(
            "GET", "orders:by_client_order_id", params={"client_order_id": client}
        )
    record(row, receipt)
    if receipt["status"] not in DONE:
        with jobs.connect() as db:
            stop = lock(db)
            b = read(
                sql(db, "SELECT * FROM sim_accounts WHERE id=?", (local,)).fetchone()
            )
            cancelled = sql(
                db,
                "SELECT 1 FROM sim_events WHERE account=? AND order_id=? AND kind IN ('CANCELLED','EXPIRED')",
                (local, client),
            ).fetchone()
            revoked = not permits(effective(db, b, stop), ticket["buy"])
        if cancelled or revoked or ticket["buy"] and (stop["frozen"] or b["status"] != "NORMAL"):
            api("DELETE", "orders/" + str(UUID(receipt["id"])))


async def serve(stop):
    while not stop.is_set():
        try:
            await asyncio.to_thread(run_once)
        except Exception as exc:
            LOG.warning("Paper comparison unavailable: %s", type(exc).__name__)
        await asyncio.sleep(5)
