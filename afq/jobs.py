"""Persistent queue for SQLite (local) and PostgreSQL (Compose)."""

from contextlib import contextmanager, nullcontext
from pathlib import Path
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
from uuid import uuid4
from . import rooms
from .data import utc, snapshot, digest, load
from .resources import budget_free_bytes, resident_mb, worker_state

BASE = Path(__file__).resolve().parents[1]
ROOT = Path(os.getenv("AFQ_DATA_DIR", BASE / "afq-data")).resolve()
MAX_AUTOMATIC_ATTEMPTS = 3


class DatabaseUnavailable(RuntimeError):
    """A new PostgreSQL connection could not be opened. No statement was sent."""


def data_root():
    room=rooms.current.get()
    if room==rooms.DEFAULT:
        return ROOT
    return ROOT/"users"/room.uid/room.market


def check_mode():
    if os.getenv("AFQ_MODE", "paper") not in {"research", "paper"}:
        raise ValueError("不支持实盘模式")


# Cache only the address returned by a successful connection to the Compose
# service. Connections, credentials, transactions and room search paths are never shared.
_compose_address = ("", 0.0)


def _open_postgres(**params):
    import psycopg

    global _compose_address
    if params["host"] != "db":
        return psycopg.connect(**params)
    address, expires = _compose_address
    if address and time.monotonic() < expires:
        try:
            return psycopg.connect(**params, hostaddr=address)
        except psycopg.OperationalError:
            # A container may have been replaced. Re-resolve once before use.
            _compose_address = ("", 0.0)
    for attempt in range(3):
        try:
            connection = psycopg.connect(**params)
        except psycopg.OperationalError as exc:
            if attempt == 2 or "temporary failure in name resolution" not in str(exc).lower():
                raise
            time.sleep(0.15 * (attempt + 1))
        else:
            _compose_address = (connection.info.hostaddr, time.monotonic() + 30)
            return connection


@contextmanager
def connect():
    check_mode()
    if os.getenv("AFQ_DB_HOST"):
        import psycopg
        from psycopg.rows import dict_row

        try:
            db = _open_postgres(
                host=os.environ["AFQ_DB_HOST"],
                dbname="afq",
                user=os.getenv("AFQ_DB_USER", "afq"),
                password=os.environ["POSTGRES_PASSWORD"],
                row_factory=dict_row,
                connect_timeout=5,
                options="-c search_path="+rooms.current.get().schema,
            )
        except psycopg.OperationalError as exc:
            raise DatabaseUnavailable("数据库暂不可用，请稍后重试") from exc
    else:
        data_root().mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(data_root() / "jobs.db", timeout=20)
        db.row_factory = sqlite3.Row
    try:
        from .sim_bus import transaction
        with transaction(db) as prepare_notifications, db:
            yield db
            prepare_notifications()
    finally:
        db.close()


def sql(db, statement, values=()):
    if not isinstance(db, sqlite3.Connection):
        statement = statement.replace("%", "%%").replace("?", "%s")
    return db.execute(statement, values)


def migrate():
    with connect() as db:
        if isinstance(db,sqlite3.Connection):
            # DDL must commit as one unit. A crash must not expose half a queue schema.
            db.execute("BEGIN IMMEDIATE")
        for path in sorted((BASE / "migrations").glob("*.sql")):
            if rooms.current.get()!=rooms.DEFAULT and int(path.name[:3])>=64:
                continue
            for stmt in path.read_text(encoding="utf8").split(";"):
                if stmt.strip():
                    sql(db, stmt)
        if isinstance(db, sqlite3.Connection):
            # SQLite has no read/insert-only roles. Register full trigger bodies
            # separately because the shared migration reader splits on semicolons.
            keys = {
                "business_events": ("seq", "id", "previous"),
                "investment_goals": ("revision", "digest"),
                "investment_reviews": ("revision",),
                "strategy_sessions": ("portfolio seq", "portfolio day", "seal"),
                "center_parts": ("id", "stream revision"),
                "profit_evidence": ("validation_id",),
                "historical_evidence": ("run_id",),
                "forward_plans": ("run_id",),
                "forward_slots": ("family day",),
                "forward_verdicts": ("run_id",),
                "trial_registry": ("job_id",),
                "trial_attempts": ("run_id",),
                "profit_watch": ("run_id day",),
                "validation_shadow": ("run_id day", "seal"),
                "validation_reviews": ("run_id day phase",),
                "paper_days": ("run_id day",),
                "paper_forecasts": ("id", "run_id decision symbol model"),
                "paper_actuals": ("id",),
                "path_pending": ("id horizon",),
                "path_actuals": ("id horizon",),
                "model_shadow_books": ("cohort day",),
                "model_experiments": ("job_id",),
                "model_requests": ("request_key",),
            }
            for table, indexes in keys.items():
                match = " OR ".join("(" + " AND ".join(f"{k}=NEW.{k}" for k in key.split()) + ")" for key in indexes)
                name = "profit_seal" if table == "profit_evidence" else table
                for operation in ("UPDATE", "DELETE", "INSERT"):
                    duplicate = f"WHEN EXISTS (SELECT 1 FROM {table} WHERE {match})" if operation == "INSERT" else ""
                    db.execute(
                        f"""CREATE TRIGGER IF NOT EXISTS {name}_guard_{operation}
                        BEFORE {operation} ON {table} {duplicate}
                        BEGIN SELECT RAISE(ABORT, 'sealed evidence is append-only'); END"""
                    )
        else:
            from .dbroles import configure

            configure(db)


def sealed_report(run, root=None, *, readonly=False):
    from .evidence import verify, LEGACY

    if readonly and not os.getenv("AFQ_DB_HOST"):
        from contextlib import closing

        uri = ((root or data_root()) / "jobs.db").resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_seals'"
            ).fetchone()
            seal = (
                db.execute(
                    "SELECT sha256 FROM run_seals WHERE run_id=?", (run,)
                ).fetchone()
                if exists
                else None
            )
    else:
        with connect() as db:
            seal = sql(
                db, "SELECT sha256 FROM run_seals WHERE run_id=?", (run,)
            ).fetchone()
    report = verify(root or data_root(), run, seal["sha256"] if seal else None)
    if not seal and report["protocol"]["version"] != LEGACY:
        raise ValueError("新版本缺少独立复核签章")
    return report


def audit(db, job, action, note):
    sql(db, "INSERT INTO audit VALUES(?,?,?,?)", (utc(), job, action, note))


def submit(
    key,
    epochs,
    offline=False,
    local=None,
    *,
    db=None,
    parent_run=None,
    annual_cost_usd=None,
    window=60,
    band_bp=12,
    network=None,
):
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}", key) or not 1 <= epochs <= 50:
        raise ValueError("无效任务标识或轮数")
    check_mode()
    if network is not None:
        from .learning import recipe
        recipe(window,band_bp,network)
        if local is None:
            from .center_rights import require
            require(("lean",),"training","validation","factor","backtest")
    if local is not None:
        _, meta = snapshot(data_root(), local, True)
        from . import center_rights
        center_rights.snapshot(meta,"training","validation","factor")
        if network is not None:
            center_rights.snapshot(meta,"backtest")
            if meta["rows"]//len(meta["symbols"]) < 2100:
                raise ValueError("V5 长周期训练至少需要 2100 个交易日")
        local = str(data_root() / "snapshots" / meta["snapshot"] / "bars.parquet")
    arguments = dict(epochs=epochs, offline=offline, local=local)
    if rooms.current.get().market=="CN":
        from .cn_snapshot import settings
        selected=settings()
        if selected:
            if not local or meta.get("calendar") not in ("XSHG","XSHE","XBSE"):
                raise ValueError("已选择 A 股因子，请使用中国市场快照")
            arguments.update(selected)
            if key.startswith("auto-gpu-v5-"):
                key+="-"+digest(json.dumps(selected).encode())[:10]
    if network is not None:
        arguments["network"]=network
    if window!=60 or band_bp!=12:
        arguments.update(window=window,band_bp=band_bp)
    if annual_cost_usd is not None:
        if type(annual_cost_usd) is not int or not 0 <= annual_cost_usd <= 100000000:
            raise ValueError("年度增量运营成本须为非负美元整数")
        arguments["annual_cost_usd"] = annual_cost_usd
    if parent_run:
        if not re.fullmatch(r"[a-f0-9]{32}", parent_run) or not key.startswith("auto-"):
            raise ValueError("自动候选的父版本无效")
        arguments["parent_run"] = parent_run
    params = json.dumps(arguments, sort_keys=True)
    jid = uuid4().hex
    now = utc()
    with connect() if db is None else nullcontext(db) as db:
        if network is not None:
            from .model_evolution import reserve
            fingerprint, existing = reserve(db, key, arguments, now)
            if existing:
                return existing
        elif sql(db,"SELECT 1 FROM model_requests WHERE request_key=?",(key,)).fetchone():
            raise ValueError("幂等键已绑定不同参数")
        sql(
            db,
            """INSERT INTO jobs(id,job_key,created_at,updated_at,state,note,params)
               VALUES(?,?,?,?,?,?,?) ON CONFLICT(job_key) DO NOTHING""",
            (jid, key, now, now, "queued", "等待运行", params),
        )
        rec = dict(sql(db, "SELECT * FROM jobs WHERE job_key=?", (key,)).fetchone())
        if rec["params"] != params:
            raise ValueError("幂等键已绑定不同参数")
        if rec["id"] == jid:
            from . import trials

            trials.submit(db, jid, params)
            if network is not None:
                sql(db, "INSERT INTO model_requests VALUES(?,?,?,?)", (key,fingerprint,jid,now))
            if local is not None:
                from .center_governance import link_snapshot
                link_snapshot(db,meta,"training",jid)
            audit(db, jid, "queued", key)
        return rec["id"]


def jobs(jid=None):
    with connect() as db:
        rows = (
            sql(db, "SELECT * FROM jobs WHERE id=?", (jid,))
            if jid
            else sql(db, "SELECT * FROM jobs ORDER BY created_at DESC LIMIT 50")
        )
        return [
            {k: v for k, v in dict(r).items() if k not in ("params", "lease", "owner")}
            for r in rows
        ]


def cancel(jid):
    with connect() as db:
        res = sql(
            db,
            """UPDATE jobs SET state='cancelled',updated_at=?,note='已取消',owner=NULL
                       WHERE id=? AND state IN ('queued','running','paused')""",
            (utc(), jid),
        )
        if res.rowcount:
            audit(db, jid, "cancelled", "operator")
        return bool(res.rowcount)


def training_control(jid, action):
    if action=="pause":
        condition="state IN ('running','queued')"
        state,note="paused","已暂停，保留最近完整轮次"
    elif action=="continue":
        condition="state IN ('paused','failed')"
        state,note="queued","按原登记方案恢复，复核已有检查点"
    else:
        raise ValueError("无效训练操作")
    with connect() as db:
        changed=sql(db,f"UPDATE jobs SET state=?,owner=NULL,note=?,updated_at=? WHERE id=? AND {condition}",
                     (state,note,utc(),jid)).rowcount
        if not changed:
            raise ValueError("任务状态已变化或不可操作")
        audit(db,jid,action,note)
    return dict(id=jid,state=state)


def claim(job=None):
    with connect() as db:
        # Serialize admission only, never hold a database lock while training.
        if isinstance(db, sqlite3.Connection):
            db.execute("BEGIN IMMEDIATE")
        elif not sql(
            db, "SELECT pg_try_advisory_xact_lock(120042) AS owned"
        ).fetchone()["owned"]:
            return None
        from .runtime_control import allowed
        if not allowed(db, "training", lock=True):
            return None
        current = time.time()
        if sql(
            db,
            "SELECT 1 FROM jobs WHERE state='running' AND lease>=? LIMIT 1",
            (current,),
        ).fetchone():
            return None
        query = (
            "SELECT * FROM jobs WHERE (state='queued' OR (state='running' AND lease<?))"
        )
        args = [current]
        # A queued GPU recovery must not silently run on CPU after a worker restart.
        if os.getenv("AFQ_TRAIN_DEVICE") != "cuda":
            query += " AND job_key NOT LIKE 'auto-gpu-v5-%'"
        if job:
            query += " AND id=?"
            args.append(job)
        row = sql(
            db,
            query
            + " ORDER BY CASE WHEN job_key LIKE 'auto-%' THEN 0 ELSE 1 END,created_at LIMIT 1",
            tuple(args),
        ).fetchone()
        if not row:
            return None
        params = json.loads(row["params"])
        if row["job_key"].startswith("auto-gpu-v5-"):
            import torch
            if not torch.cuda.is_available():
                return None
        if params.get("network") and row["state"] == "running":
            attempts = sql(
                db,
                """SELECT count(*) AS n FROM trial_attempts WHERE job_id=?
                   AND started_at>=coalesce((SELECT max(at_utc) FROM audit
                   WHERE job_id=? AND action='continue'),'')""",
                (row["id"],row["id"]),
            ).fetchone()["n"]
            if attempts >= MAX_AUTOMATIC_ATTEMPTS:
                reason = "模型训练连续中断，已停止自动恢复，请核对资源和数据后继续"
                sql(db, """UPDATE jobs SET state='failed',owner=NULL,note=?,updated_at=?
                       WHERE id=? AND state='running' AND lease<?""",
                    (reason,utc(),row["id"],current))
                audit(db,row["id"],"recovery-limit",reason)
                return None
        token = uuid4().hex
        res = sql(
            db,
            """UPDATE jobs SET state='running',owner=?,lease=?,updated_at=?,note='准备运行'
            WHERE id=? AND (state='queued' OR (state='running' AND lease<?))""",
            (token, current + 180, utc(), row["id"], current),
        )
        if res.rowcount != 1:
            return None
        audit(db, row["id"], "claim", token)
        from . import trials

        try:
            params["trial"] = trials.begin(db, row["id"], token, row["params"])
        except trials.FrozenTrialMismatch as exc:
            sql(db, """UPDATE jobs SET state='failed',owner=NULL,lease=0,note=?,updated_at=?
                      WHERE id=? AND owner=?""", (str(exc), utc(), row["id"], token))
            audit(db, row["id"], "registration-mismatch", str(exc))
            return None
        return row["id"], token, params


class Budget:
    def __init__(self, job, owner):
        self.job, self.owner = job, owner
        self.deadline = time.monotonic() + int(os.getenv("AFQ_MAX_SECONDS", "3600"))
        self.minimum = int(os.getenv("AFQ_MIN_FREE_MB", "512")) * 1024**2
        self.max_memory = int(os.getenv("AFQ_MAX_MEMORY_MB", "3072"))
        self.next_poll = 0.0

    def check(self,*,force=False):
        now = time.monotonic()
        if now >= self.deadline:
            raise TimeoutError("超过研究时间预算")
        if not force and now < self.next_poll:
            return
        self.next_poll = now + 1
        if budget_free_bytes(data_root()) < self.minimum:
            raise RuntimeError("磁盘余量不足，停止训练")
        if (resident_mb() or 0) > self.max_memory:
            raise RuntimeError("工作进程内存超出预算，停止训练")
        with connect() as db:
            if not sql(
                db,
                "SELECT 1 FROM jobs WHERE id=? AND owner=? AND state='running' AND lease>?",
                (self.job, self.owner, time.time()),
            ).fetchone():
                raise InterruptedError("任务已取消或租约失效")


def run_one(jid=None):
    work = claim(jid)
    if not work:
        return False
    job, owner, params = work
    stop = threading.Event()
    budget = Budget(job, owner)

    step = 0

    def update(state, note, run=None, seal=None, epoch=None):
        nonlocal step
        stamp = utc()
        with connect() as db:
            res = sql(
                db,
                """UPDATE jobs SET lease=?,updated_at=?,state=?,note=?,run_id=?
                     WHERE id=? AND state='running' AND owner=? AND lease>?""",
                (time.time() + 180, stamp, state, note, run, job, owner, time.time()),
            )
            if not res.rowcount:
                raise InterruptedError("任务已取消或租约无效")
            if epoch is not None:
                step += 1
                sql(db, "INSERT INTO model_training_epochs VALUES(?,?,?,?,?)",
                    (job, owner, step, stamp, json.dumps(dict(epoch, memory_mb=resident_mb()), allow_nan=False)))
            if state == "done":
                out = data_root() / "runs" / run
                if not seal or digest((out / "checksums.json").read_bytes()) != seal:
                    raise ValueError("独立复核期间证据发生变化")
                report = load(out / "report.json")
                gate = report["gate"]
                sql(db, "INSERT INTO run_seals VALUES(?,?,?)", (run, seal, utc()))
                sql(
                    db,
                    "INSERT INTO model_registry VALUES(?,?,?,?)",
                    (run, gate["status"], 0, gate["reason"]),
                )
                contest = report.get("competition") or {}
                if "incremental_eligible" in contest:
                    audit(db, run, "incremental-screen",
                          "passed" if contest["incremental_eligible"] else "blocked")
            audit(db, job, state, note)
        print(job, state, note, flush=True)

    def heartbeat():
        last_lease = time.monotonic()
        while not stop.wait(5):
            worker_state(data_root())
            if time.monotonic() - last_lease < 30:
                continue
            last_lease = time.monotonic()
            try:
                with connect() as db:
                    res = sql(
                        db,
                        "UPDATE jobs SET lease=? WHERE id=? AND owner=? AND state='running' AND lease>?",
                        (time.time() + 180, job, owner, time.time()),
                    )
                    if not res.rowcount:
                        return
            except DatabaseUnavailable:
                continue

    from contextvars import copy_context
    thread = threading.Thread(target=copy_context().run, args=(heartbeat,), daemon=True)
    thread.start()
    try:
        budget.check()
        from .pipeline import research

        with connect() as db:
            key = sql(db, "SELECT job_key FROM jobs WHERE id=?", (job,)).fetchone()["job_key"]
        if key.startswith("auto-gpu-v5-"):
            from .center_rights import snapshot as check_source
            _, meta = snapshot(data_root(), params["local"], True)
            check_source(meta, "automated")

        research(
            data_root(),
            owner,
            progress=lambda msg: update("running", msg),
            on_epoch=lambda msg, row: update("running", msg, epoch=row),
            check=budget.check,
            **params,
        )
        update("running", "在独立进程核验模型与快照")
        budget.check(force=True)
        seal = digest((data_root() / "runs" / owner / "checksums.json").read_bytes())
        subprocess.run(
            [sys.executable, "-m", "afq.recheck", owner],
            check=True,
            env=dict(os.environ, AFQ_DATA_DIR=str(data_root()), AFQ_RECHECK_MARKET=rooms.current.get().market),
            timeout=240,
        )
        budget.check(force=True)
        update("done", "已完成模拟回放与对账", owner, seal)
    except InterruptedError:
        pass
    except DatabaseUnavailable:
        # Only the next lease holder can resume. Never replay a write in place.
        raise
    except Exception as exc:
        traceback.print_exc()
        try:
            update("failed", f"{type(exc).__name__} · {str(exc)[:200]}")
        except InterruptedError:
            pass
        if jid:
            raise
    finally:
        stop.set()
        thread.join(timeout=3)
    return True


def event_worker():
    from .model_events import tick
    import logging
    while True:
        try:
            from .runtime_control import active
            def process_events():
                if active("training"):
                    tick()
            process_events()
            rooms.each(process_events)
        except Exception as exc:
            # Do not log payloads, API exceptions or credentials.
            logging.warning("外部事件分析暂停，本地模型继续运行 %s", type(exc).__name__)
        time.sleep(60)


def worker():
    from . import runtime_control, backtest_jobs, profit_jobs, strategy_jobs, factor_jobs
    handlers = dict(training=run_one, backtest=backtest_jobs.process, profit=profit_jobs.idle,
                    strategy=strategy_jobs.idle, factor=factor_jobs.idle)
    # A dashboard grant can arrive after worker startup. tick() checks it before any I/O.
    threading.Thread(target=event_worker, name="model-events", daemon=True).start()
    order = list(handlers)
    delay = 2
    cursor = 0
    while True:
        try:
            batch = [rooms.DEFAULT, *rooms.active()]
            processed = False
            for offset in range(len(batch)):
                idx = (cursor+offset)%len(batch)
                with rooms.activate(batch[idx]):
                    worker_state(data_root())
                    with connect() as db:
                        config = runtime_control.read(db)
                    for key in sorted(order, key=lambda k: config["settings"][k]["priority"]):
                        if runtime_control.permits(config, key) and handlers[key]():
                            order.remove(key)
                            order.append(key)
                            processed = True
                            cursor = (idx+1)%len(batch)
                            break
                if processed:
                    break
            if not processed:
                time.sleep(2)
            delay = 2
        except DatabaseUnavailable:
            print(f"数据库连接中断，{delay} 秒后重新检查任务租约", flush=True)
            time.sleep(delay)
            delay = min(60, delay * 2)
