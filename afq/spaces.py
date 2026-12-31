"""Market workspaces. Actor comes exclusively from the authenticated request."""

import asyncio
import json
import logging
import os
import secrets
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from hashlib import pbkdf2_hmac
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from . import (
    rooms,
    space_feed,
    local_login,
    space_engine as engine,
    space_market as feed,
)
from .access import authenticate_space, TOKENS
from .jobs import connect, sql


def actor(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if os.getenv("AFQ_WORKSPACES") != "1":
        raise HTTPException(404)
    if request.state.role != "research":
        raise HTTPException(403, "请使用研究账号")
    return getattr(request.state, "uid", "owner")


router = APIRouter(prefix="/api/v1/spaces", dependencies=[Depends(authenticate_space)])
Actor = Depends(actor)


def admin(uid):
    if uid != "owner":
        raise HTTPException(403, "需要管理员权限")


def user(db, uid, lock=False):
    if lock:
        sql(db, "UPDATE ws_users SET quota=quota WHERE id=?", (uid,))
    row = sql(db, "SELECT * FROM ws_users WHERE id=? AND enabled=1", (uid,)).fetchone()
    if not row:
        raise HTTPException(401, "账号已停用")
    return row


@contextmanager
def scoped(uid, market, write=False):
    with connect() as db:
        who = user(db, uid, write)
        if (
            market not in feed.MARKETS
            or market not in who["markets"].split(",")
            or not sql(
                db, "SELECT 1 FROM ws_markets WHERE market=? AND enabled=1", (market,)
            ).fetchone()
        ):
            raise HTTPException(403, "市场未开放或无权限")
        key = (uid, market)
        if write:
            sql(
                db,
                "INSERT INTO ws_spaces VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                (
                    *key,
                    json.dumps(
                        dict(
                            cash=engine.INITIAL,
                            equity=engine.INITIAL,
                            positions={},
                            day="",
                        )
                    ),
                    "[]",
                ),
            )
        space = sql(
            db, "SELECT * FROM ws_spaces WHERE uid=? AND market=?", key
        ).fetchone()
        try:
            yield db, key, space, who
        except ValueError as e:
            raise HTTPException(422, str(e)) from None


@router.get("")
def profile(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if os.getenv("AFQ_WORKSPACES") != "1":
        raise HTTPException(404)
    if request.state.role != "research" and not hasattr(request.state, "uid"):
        # Existing independent review credentials belong only to the historical US service.
        with connect() as db:
            active = sql(
                db, "SELECT enabled FROM ws_markets WHERE market='US'"
            ).fetchone()
            return dict(
                role=request.state.role,
                admin=False,
                legacy=True,
                last="",
                markets=[feed.describe(db, "US")]
                if active and active["enabled"]
                else [],
                reserved=feed.RESERVED,
            )
    uid = getattr(request.state, "uid", "owner")
    with connect() as db:
        who = user(db, uid)
        enabled = {
            r["market"]
            for r in sql(db, "SELECT market FROM ws_markets WHERE enabled=1")
        }
        return dict(
            role=request.state.role,
            admin=uid == "owner" and request.state.role == "research",
            last=who["last_market"],
            markets=[
                feed.describe(db, m)
                for m in feed.MARKETS
                if m in enabled and m in who["markets"].split(",")
            ],
            reserved=feed.RESERVED,
        )


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Account(Body):
    name: str = Field(pattern=r"^[a-zA-Z0-9_一-龥-]{2,32}$")
    password: SecretStr | None = Field(default=None, min_length=10, max_length=128)
    enabled: bool = True
    markets: list[Literal["CN", "US", "HK"]] = Field(min_length=1, max_length=3)
    quota: int = Field(default=2, ge=1, le=6)


@router.get("/admin")
def settings(uid=Actor):
    admin(uid)
    with connect() as db:
        return dict(
            accounts=[
                dict(r)
                for r in sql(
                    db,
                    "SELECT name,enabled,markets,quota FROM ws_users WHERE id!='owner' ORDER BY name",
                )
            ],
            enabled=[
                r["market"]
                for r in sql(db, "SELECT market FROM ws_markets WHERE enabled=1")
            ],
            tasks=[
                dict(r)
                for r in sql(
                    db,
                    """SELECT u.name,t.market,t.kind,t.state,t.checked
            FROM ws_users u JOIN ws_tasks t ON t.uid=u.id ORDER BY t.checked DESC""",
                )
            ],
        )


@router.post("/admin/users")
def account(body: Account, uid=Actor):
    admin(uid)
    if body.name.lower() in {*TOKENS, "dev", "owner"} or body.name == os.getenv(
        "AFQ_LOCAL_USERNAME"
    ):
        raise HTTPException(409, "保留账号")
    markets = ",".join(dict.fromkeys(body.markets))
    with connect() as db:
        if body.password:
            salt = secrets.token_bytes(16)
            hashed = pbkdf2_hmac(
                "sha256",
                body.password.get_secret_value().encode(),
                salt,
                local_login.ITERATIONS,
            )
            if not sql(
                db,
                """INSERT INTO ws_users(id,name,secret,enabled,markets,quota)
                    VALUES(?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
                (
                    uuid4().hex,
                    body.name,
                    salt.hex() + ":" + hashed.hex(),
                    int(body.enabled),
                    markets,
                    body.quota,
                ),
            ).rowcount:
                raise HTTPException(409, "账号已存在")
        else:
            old = sql(
                db, "SELECT id FROM ws_users WHERE name=?", (body.name,)
            ).fetchone()
            if not old:
                raise HTTPException(404, "未找到账号")
            sql(
                db,
                "UPDATE ws_users SET enabled=?,markets=?,quota=? WHERE id=?",
                (int(body.enabled), markets, body.quota, old["id"]),
            )
            with local_login._lock:
                for token, (_, owner, _) in list(local_login._sessions.items()):
                    if owner == old["id"]:
                        del local_login._sessions[token]
    return {"saved": True}


class RoleAccess(Body):
    name: str = Field(min_length=2, max_length=32)
    role: Literal["viewer", "risk", "trader", "validator"]
    password: SecretStr | None = Field(default=None, min_length=10, max_length=128)


@router.post("/admin/roles")
def manage_role(body: RoleAccess, uid=Actor):
    admin(uid)
    secret = ""
    if body.password:
        salt = secrets.token_bytes(16)
        key = pbkdf2_hmac("sha256", body.password.get_secret_value().encode(), salt, local_login.ITERATIONS)
        secret = salt.hex() + ":" + key.hex()
    with connect() as db:
        row = sql(db, "SELECT id FROM ws_users WHERE name=?", (body.name,)).fetchone()
        if not row:
            raise HTTPException(404, "未找到账号")
        sql(db, """INSERT INTO ws_roles(uid,role,secret) VALUES(?,?,?)
            ON CONFLICT(uid,role) DO UPDATE SET secret=excluded.secret""",
            (row["id"], body.role, secret))
    with local_login._lock:
        for token, (_, owner, role) in list(local_login._sessions.items()):
            if owner == row["id"] and role == body.role:
                del local_login._sessions[token]
    return {"enabled": bool(secret)}


@router.post("/admin/markets/{market}")
def toggle(market: str, enabled: bool, uid=Actor):
    admin(uid)
    if market not in feed.MARKETS:
        raise HTTPException(403, "预留市场")
    with connect() as db:
        sql(
            db, "UPDATE ws_markets SET enabled=? WHERE market=?", (int(enabled), market)
        )
    return {"saved": True}


class Feed(Body):
    exchange: str
    asset: str
    symbol: str = Field(max_length=12)
    lot: int = Field(gt=0, le=100000)
    enabled: bool


@router.post("/{market}/feed")
def configure_feed(market: str, body: Feed, uid=Actor):
    admin(uid)
    with scoped(uid, market, True) as (db, *_):
        space_feed.ticker(market, body.exchange, body.symbol)
        if body.asset not in feed.MARKETS[market]["assets"]:
            raise ValueError("当前市场不支持该品种")
        if not sql(
            db,
            """INSERT INTO ws_feeds(market,symbol,exchange,asset,lot,enabled)
            VALUES(?,?,?,?,?,?) ON CONFLICT(market,symbol) DO UPDATE SET enabled=excluded.enabled,
            due=0,lease='',note='等待采集' WHERE ws_feeds.exchange=excluded.exchange
            AND ws_feeds.asset=excluded.asset AND ws_feeds.lot=excluded.lot""",
            (
                market,
                body.symbol,
                body.exchange,
                body.asset,
                body.lot,
                int(body.enabled),
            ),
        ).rowcount:
            raise ValueError("证券交易所、类别或每手数量与现有配置冲突")
    return dict(saved=True)


class Bar(Body):
    day: date
    close: Decimal = Field(gt=0, le=100000000, decimal_places=4)


class Upload(Body):
    exchange: str
    asset: str
    symbol: str = Field(max_length=12)
    lot: int = Field(gt=0, le=100000)
    source: str = Field(min_length=2, max_length=80)
    bars: list[Bar] = Field(min_length=1, max_length=5000)


@router.post("/{market}/bars")
def upload(market: str, body: Upload, uid=Actor):
    admin(uid)
    with scoped(uid, market) as (db, *_):
        if body.source.startswith("tencent_") or body.source == "tushare_cn":
            raise ValueError("保留来源标识")
        return dict(inserted=feed.upload(db, market, body))


@router.post("/{market}/enter")
def enter(market: str, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if os.getenv("AFQ_WORKSPACES") != "1":
        raise HTTPException(404)
    uid = getattr(request.state, "uid", "owner")
    with scoped(uid, market, True) as (db, *_):
        room = rooms.Room(uid, market)
        rooms.provision(db, room)
        sql(db, "UPDATE ws_users SET last_market=? WHERE id=?", (market, uid))
    return dict(market=market, token=rooms.issue(request, room))


@router.get("/{market}/summary")
def summary(market: str, symbol: str = "", uid=Actor):
    with scoped(uid, market) as (db, key, space, _):
        if not space:
            raise HTTPException(409, "请先进入市场")
        from .shared_catalog import source
        quotes = [
            dict(r)
            for r in sql(
                db,
                f"""SELECT symbol,last_day AS day,priced_days AS bars
            FROM {source(db)} WHERE market=? ORDER BY symbol""",
                (market,),
            )
        ]
        tasks = [
            dict(r)
            for r in sql(
                db,
                """SELECT kind,symbol,lookback,state,note FROM ws_tasks
                 WHERE uid=? AND market=?""",
                key,
            )
        ]
        rows = sql(
            db,
            """SELECT * FROM ws_records WHERE uid=? AND market=?
                        ORDER BY created DESC,id DESC LIMIT 50""",
            key,
        )
        records = []
        for row in rows:
            body = json.loads(row["body"])
            body.pop("inputs", None)
            records.append(
                dict(id=row["id"], kind=row["kind"], created=row["created"], **body)
            )
        feeds = [
            dict(r)
            for r in sql(
                db,
                """SELECT symbol,exchange,asset,lot,enabled,
            note,checked FROM ws_feeds WHERE market=? ORDER BY symbol""",
                (market,),
            )
        ]
        return dict(
            market=market,
            feeds=feeds,
            orders=[
                dict(r)
                for r in sql(
                    db,
                    """SELECT id,symbol,day,state,note FROM ws_orders
                    WHERE uid=? AND market=? ORDER BY created DESC LIMIT 20""",
                    key,
                )
            ],
            watch=json.loads(space["watch"]),
            portfolio=json.loads(space["portfolio"]),
            quotes=quotes,
            records=records,
            tasks=tasks,
            bars=[dict(r) for r in engine.series(db, market, symbol)] if symbol else [],
        )


@router.get("/{market}/records/{ident}")
def detail(market: str, ident: str, uid=Actor):
    with scoped(uid, market) as (db, key, *_):
        row = sql(
            db,
            "SELECT body FROM ws_records WHERE uid=? AND market=? AND id=?",
            (*key, ident),
        ).fetchone()
        if not row:
            raise HTTPException(404)
        return json.loads(row["body"])


class Task(Body):
    kind: Literal["auto", "train", "watch"]
    action: Literal["start", "pause", "resume"]
    symbol: str = Field(max_length=12)
    lookback: int = Field(default=5, ge=1, le=120)


@router.post("/{market}/tasks")
def schedule(market: str, body: Task, uid=Actor):
    with scoped(uid, market, True) as (db, key, space, who):
        if not engine.series(db, market, body.symbol):
            raise ValueError("当前市场无该证券行情")
        if body.kind == "watch":
            watch = set(json.loads(space["watch"]))
            watch.symmetric_difference_update([body.symbol])
            sql(
                db,
                "UPDATE ws_spaces SET watch=? WHERE uid=? AND market=?",
                (json.dumps(sorted(watch)), *key),
            )
            return dict(saved=True)
        if body.action != "pause":
            count = sql(
                db,
                """SELECT COUNT(*) AS n FROM ws_tasks WHERE uid=? AND state='active'
                AND NOT (market=? AND kind=?)""",
                (*key, body.kind),
            ).fetchone()["n"]
            if count >= who["quota"]:
                raise HTTPException(409, "已达账号任务配额，请暂停其他任务")
        if body.action == "start":
            changed = sql(
                db,
                """INSERT INTO ws_tasks VALUES(?,?,?,?,?,'active',0,'')
                ON CONFLICT(uid,market,kind) DO UPDATE SET symbol=excluded.symbol,
                lookback=excluded.lookback,state='active',checked=0,note=''
                WHERE ws_tasks.state!='active'""",
                (*key, body.kind, body.symbol, body.lookback),
            ).rowcount
        else:
            state = "paused" if body.action == "pause" else "active"
            changed = sql(
                db,
                """UPDATE ws_tasks SET state=?,checked=0 WHERE uid=? AND market=?
                AND kind=? AND state IN ('paused','active')""",
                (state, *key, body.kind),
            ).rowcount
        if not changed:
            raise HTTPException(409, "任务状态已变化，请刷新")
        return dict(saved=True)


class Policy(Body):
    cap: int = Field(ge=1, le=100)
    paused: bool
    goal: str = Field(max_length=120)


@router.post("/{market}/policy")
def policy(market: str, body: Policy, uid=Actor):
    with scoped(uid, market, True) as (db, key, space, _):
        book = json.loads(space["portfolio"])
        book.update(body.model_dump())
        sql(
            db,
            "UPDATE ws_spaces SET portfolio=? WHERE uid=? AND market=?",
            (json.dumps(book), *key),
        )
    return dict(saved=True)


class Order(Body):
    day: date
    symbol: str = Field(max_length=12)
    side: Literal["buy", "sell"]
    lots: int = Field(ge=1, le=100000)


@router.post("/{market}/replay")
def replay(market: str, body: Order, uid=Actor):
    if os.getenv("PAPER_TRADING_ENABLED", "true").lower() != "true":
        raise HTTPException(403, "模拟交易已关闭")
    with scoped(uid, market, True) as (db, key, space, _):
        return dict(id=engine.replay(db, key, space, body))


@router.post("/{market}/orders")
def queue_order(market: str, body: Order, uid=Actor):
    from .sim_store import guard

    with scoped(uid, market, True) as (db, key, space, _):
        guard()
        rows = engine.series(db, market, body.symbol)
        if not rows or rows[-1]["day"] != body.day.isoformat():
            raise ValueError("只能在最新日线后挂单")
        engine.check_uses(rows[-1:], "paper", "risk")
        book = json.loads(space["portfolio"])
        if (
            book.get("paused")
            or book["day"] > body.day.isoformat()
            or not sql(
                db,
                "SELECT 1 FROM runtime_system CROSS JOIN paper_stop WHERE state='RUNNING' AND frozen=0",
            ).fetchone()
        ):
            raise ValueError("账户已暂停或决策日期无效")
        ident = uuid4().hex
        from .data import utc

        if not sql(
            db,
            """INSERT INTO ws_orders VALUES(?,?,?,?,'pending',?,?,?,'等待下一根日线')
            ON CONFLICT DO NOTHING""",
            (
                *key,
                ident,
                body.model_dump_json(),
                body.symbol,
                body.day.isoformat(),
                utc(),
            ),
        ).rowcount:
            raise ValueError("当前工作空间已有待成交委托")
        return dict(id=ident)


@router.post("/{market}/orders/{ident}/cancel")
def cancel(market: str, ident: str, uid=Actor):
    with scoped(uid, market, True) as (db, key, *_):
        if not sql(
            db,
            """UPDATE ws_orders SET state='cancelled',note='已撤销'
                WHERE uid=? AND market=? AND id=? AND state='pending'""",
            (*key, ident),
        ).rowcount:
            raise HTTPException(404)
        return dict(saved=True)


def settle():
    from .sim_store import guard

    with connect() as db:
        orders = sql(
            db,
            """SELECT o.* FROM ws_orders o JOIN ws_users u ON o.uid=u.id
             JOIN ws_markets m ON m.market=o.market
             WHERE state='pending' AND u.enabled=1 AND m.enabled=1
             AND ','||u.markets||',' LIKE '%,'||o.market||',%'
             AND EXISTS(SELECT 1 FROM ws_prices p WHERE p.market=o.market AND p.symbol=o.symbol AND p.day>o.day)
             ORDER BY o.created LIMIT 50""",
        ).fetchall()
    for row in orders:
        try:
            with scoped(row["uid"], row["market"], True) as (db, key, space, _):
                if not sql(
                    db,
                    "SELECT 1 FROM ws_orders WHERE uid=? AND market=? AND id=? AND state='pending'",
                    (*key, row["id"]),
                ).fetchone():
                    continue
                try:
                    guard()
                    receipt = engine.replay(
                        db, key, space, Order.model_validate_json(row["body"])
                    )
                    state, note = "filled", "成交 " + receipt
                except ValueError as exc:
                    state, note = "rejected", str(exc)
                sql(
                    db,
                    "UPDATE ws_orders SET state=?,note=? WHERE uid=? AND market=? AND id=?",
                    (state, note, *key, row["id"]),
                )
        except HTTPException:
            continue


async def ingest(stop):
    while not stop.is_set():
        for operation in (feed.bridge, engine.index_history):
            try:
                await asyncio.to_thread(operation)
            except Exception:
                logging.exception("Shared data import will retry")
        try:
            await asyncio.wait_for(stop.wait(), 30)
        except asyncio.TimeoutError:
            pass


async def serve(stop):
    while not stop.is_set():
        try:
            await asyncio.to_thread(settle)
            queue = await asyncio.to_thread(engine.pending)
            for i in range(0, len(queue), 2):
                await asyncio.gather(
                    *(
                        asyncio.to_thread(engine.run_one, *item)
                        for item in queue[i : i + 2]
                    )
                )
        except Exception:
            logging.exception("Workspace scheduler will retry")
        try:
            await asyncio.wait_for(stop.wait(), 3)
        except asyncio.TimeoutError:
            pass
