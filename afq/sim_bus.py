"""Transactional, account-local invalidations. Subscribers receive no account data here."""

import asyncio
import json
import logging
import os
import threading
import time
from uuid import uuid4
from contextlib import contextmanager
from contextvars import ContextVar
from . import rooms
from collections import defaultdict

_pending = ContextVar("paper_messages", default=None)
_lock = threading.Lock()
_readers = defaultdict(set)
_listener = None
_source = uuid4().hex
_topics = frozenset(
    (
        "account",
        "risk",
        "market",
        "holdings",
        "forecast",
        "execution",
        "curve",
        "health",
        "statistics",
        "broker",
    )
)


def scoped_id(uid):
    room=rooms.current.get()
    return uid if room==rooms.DEFAULT else room.schema+":"+uid


def _dispatch(uid, topics):
    with _lock:
        listeners = (
            tuple(_readers.get(uid, ()))
            if uid
            else tuple(r for items in _readers.values() for r in items)
        )
    for receiver in listeners:
        receiver.notify(topics)


def _receive(payload):
    # An invalidation can only ask the API to re-read an authorised account.
    # Never accept balances, permissions or commands from the channel.
    try:
        sender, uid, names = json.loads(payload)
        if sender == _source or not isinstance(uid, str) or not isinstance(names, list):
            return
        topics = _topics.intersection(names)
    except (TypeError, ValueError):
        return
    if topics:
        _dispatch(uid, topics)


def _listen():
    """One autocommit LISTEN connection per API process, only while streams exist."""
    from . import jobs
    import psycopg

    global _listener
    while True:
        with _lock:
            if not _readers:
                _listener = None
                return
        try:
            with jobs.connect() as db:
                db.autocommit = True
                db.execute("LISTEN afq_sim_kpi_v1")
                while True:
                    for event in db.notifies(timeout=2):
                        _receive(event.payload)
                    with _lock:
                        if not _readers:
                            break
        except (psycopg.Error, jobs.DatabaseUnavailable):
            logging.getLogger(__name__).warning("KPI listener disconnected, retrying")
            time.sleep(3)


@contextmanager
def transaction(db):
    group = defaultdict(set)
    token = _pending.set((db, group))

    def prepare():
        if not group or not os.getenv("AFQ_DB_HOST"):
            return
        # PostgreSQL delivers NOTIFY only at commit. A savepoint keeps an
        # unavailable notification channel from breaking the paper journal.
        import psycopg

        try:
            with db.transaction():
                for uid, topics in group.items():
                    payload = json.dumps([_source, uid, sorted(topics)])
                    db.execute("SELECT pg_notify('afq_sim_kpi_v1', %s)", (payload,))
        except psycopg.Error:
            logging.getLogger(__name__).warning("KPI notifications unavailable")

    try:
        yield prepare
    finally:
        _pending.reset(token)
    # Only reached after the database context successfully committed.
    for uid, topics in group.items():
        _dispatch(uid, topics)


def publish(db, uid, *topics):
    pending = _pending.get()
    if pending and pending[0] is db:
        pending[1][scoped_id(uid)].update(topics)


def saved(db, uid, events):
    topics = {"account"}
    for e in events:
        k = e["kind"]
        if k in {
            "DAY",
            "MARK",
            "DIVIDEND_RECEIVABLE",
            "DEPOSIT",
            "WITHDRAWAL",
            "SPLIT",
            "RENAME",
        }:
            topics.add("curve")
        if k in {"OUTCOME", "DECISION", "ROTATION"}:
            topics.add("forecast")
        if k in {"FILL", "SPLIT", "RENAME", "MARK"}:
            topics.add("holdings")
        if k in {"TICK", "MARK", "HALT", "RESUME_QUOTE"}:
            topics.add("market")
        if k in {
            "CREATED",
            "SUBMITTED",
            "PARTIALLY_FILLED",
            "FILLED",
            "FILL",
            "REVIEW",
            "ACCEPTED",
            "CANCELLED",
            "EXPIRED",
            "REJECTED",
            "RISK_REJECTED",
        }:
            topics.add("execution")
        if k in {"CONTROL", "RISK", "TRIGGER", "HALT", "ROTATION"}:
            topics.add("risk")
    publish(db, uid, *topics)


class Receiver:
    """Slow readers merge topics instead of accumulating unbounded event queues."""

    def __init__(self, uid):
        self.uid = scoped_id(uid)
        self.topics = set()
        self.loop = asyncio.get_running_loop()
        self.ready = asyncio.Event()
        self.lock = threading.Lock()

    def notify(self, topics):
        with self.lock:
            wake = not self.topics
            self.topics.update(topics)
            if wake:
                try:
                    self.loop.call_soon_threadsafe(self.ready.set)
                except RuntimeError:
                    pass  # subscriber loop has shut down

    async def next(self):
        try:
            await asyncio.wait_for(self.ready.wait(), timeout=1)
            await asyncio.sleep(0.08)
        except TimeoutError:
            pass
        # Clock also re-evaluates quote expiry, permissions and other writers.
        with self.lock:
            self.ready.clear()
            topics, self.topics = self.topics, set()
        return topics or {"clock"}

    def __enter__(self):
        global _listener
        with _lock:
            _readers[self.uid].add(self)
            if os.getenv("AFQ_DB_HOST") and not (_listener and _listener.is_alive()):
                _listener = threading.Thread(
                    target=_listen, name="sim-kpi-listener", daemon=True
                )
                _listener.start()
        return self

    def __exit__(self, *args):
        with _lock:
            _readers[self.uid].discard(self)
            if not _readers[self.uid]:
                del _readers[self.uid]


def changed(delta):
    topics = set()
    for name, fields in {
        "account": (
            "metrics",
            "cash",
            "frozen",
            "credit",
            "realized",
            "costs",
            "capital",
            "revision",
        ),
        "market": ("market", "stale", "covered", "quotes", "latest"),
        "risk": (
            "stop",
            "status",
            "limits",
            "permission",
            "level",
            "checked",
            "simulation",
            "checks",
            "risk_event",
            "blocked",
            "system",
            "runtime",
        ),
        "execution": ("orders", "execution", "closed", "active", "partial", "unknown"),
        "forecast": (
            "recent",
            "signals",
            "model",
            "version",
            "funnel",
            "last_decision",
            "prediction_coverage",
            "outcome_seq",
            "strategy",
        ),
        "curve": ("latest_mark", "last_review", "day", "net_deposits"),
        "holdings": ("positions", "weights", "attribution"),
    }.items():
        if any(field in delta for field in fields):
            topics.add(name)
    return topics
