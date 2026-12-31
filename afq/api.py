"""Local research API. No route or transport for live trading."""

from .rooms import current as room_context
import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path
from contextlib import asynccontextmanager

import duckdb
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Request,
    Response,
)
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from . import ai_api, ai_research
from . import data_browser, browser_management, browser_export
from . import jobs, paper_api, automation, auto_api, market, center, center_api, center_push
from . import (factor_api, strategy_api, backtest_api, profit_api, autonomous_api,
               runtime_api, sim_api, center_bars)
from .access import development, authenticate as authorize
from . import local_login, spaces, space_feed, rooms
from . import portfolio_view, validation_kpis, resources
from .data import load, save, atomic, digest, utc, snapshot as create_snapshot
from starlette.concurrency import run_in_threadpool


@asynccontextmanager
async def lifespan(_app):
    jobs.check_mode()
    from . import sim_runtime, sim_store
    sim_store.guard()
    from . import trading_control
    trading_control.startup()
    for active_room in rooms.active():
        with rooms.activate(active_room):
            trading_control.startup()
    from . import sim_broker
    comparison = sim_broker.setup()
    stop = asyncio.Event()
    runner = asyncio.create_task(automation.serve(stop))
    collector = asyncio.create_task(market.serve(stop))
    workers = [asyncio.create_task(center.serve(stop, fast)) for fast in (False, True)]
    workers.append(asyncio.create_task(center_push.serve(stop)))
    workers.append(asyncio.create_task(ai_research.serve(stop)))
    workers.append(asyncio.create_task(center_api.center_kpis.serve(stop)))
    if os.getenv("AFQ_DELAYED_SIP") == "1":
        workers.append(asyncio.create_task(center_push.serve(stop, "delayed_sip")))
    if os.getenv("AFQ_WORKSPACES") == "1":
        workers.append(asyncio.create_task(spaces.serve(stop)))
        workers.append(asyncio.create_task(spaces.ingest(stop)))
        workers.append(asyncio.create_task(space_feed.serve(stop)))
    workers.append(asyncio.create_task(sim_runtime.serve(stop)))
    if comparison:
        workers.append(asyncio.create_task(sim_broker.serve(stop)))
    try:
        yield
    finally:
        stop.set()
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        await asyncio.gather(runner, collector)


app = FastAPI(title="恒丰量化", version="1.2.0", lifespan=lifespan)
app.add_middleware(rooms.Middleware)


@app.exception_handler(jobs.DatabaseUnavailable)
async def database_unavailable(_request: Request, _exc: jobs.DatabaseUnavailable):
    return JSONResponse({"detail":"数据库暂不可用，请稍后重试"}, status_code=503,
                        headers={"Retry-After":"10"})


@app.get("/health/live")
def live():
    return {"alive": True, "live_trading": False}


@app.get("/health/ready")
def ready():
    try:
        with jobs.connect() as db:
            jobs.sql(db, "SELECT 1 FROM jobs LIMIT 1")
            jobs.sql(db, "SELECT 1 FROM runtime_system CROSS JOIN runtime_trade LIMIT 1")
        if not development() and len(os.getenv("AFQ_TOKEN", "")) < 24:
            raise ValueError("token missing")
    except Exception:
        raise HTTPException(503, "服务尚未就绪") from None
    return {
        "ready": True,
        "login_required": not development(),
        "local_login": local_login.enabled(),
        "workspaces": os.getenv("AFQ_WORKSPACES") == "1",
        "environment": os.getenv("AFQ_MODE", "paper"),
        "live_trading": False,
    }


api = APIRouter(prefix="/api/v1", dependencies=[Depends(authorize)])


class Run(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    network: str | None = Field(default=None,max_length=32)
    epochs: int = Field(5, ge=1, le=50)
    window: int = Field(60,ge=5,le=60)
    band_bp: int = Field(12,ge=12,le=500)
    offline: bool = False
    annual_cost_usd: int | None = Field(None, ge=0, le=100000000)
    archive: bool = False
    snapshot_id: str | None = Field(default=None, pattern="^[a-f0-9]{20}$")


@api.post("/training-runs", status_code=202)
@api.post("/backtests", status_code=202)
def submit(
    body: Run,
    response: Response,
    idempotency_key: str = Header(pattern=r"^[A-Za-z0-9._-]{1,100}$"),
):
    try:
        if idempotency_key.startswith("auto-"):
            raise ValueError("自动任务标识为调度器保留")
        local = None
        if rooms.current.get().market!="US" and not body.snapshot_id:
            raise ValueError("请先选择当前市场的行情快照，不支持使用美股示例或归档")
        if body.snapshot_id:
            if body.archive:
                raise ValueError("请选择单一数据来源")
            info = snapshot(body.snapshot_id)
            if body.network and info["rows"]//len(info["symbols"])<2100:
                raise ValueError("V5 长周期训练至少需要 2100 个交易日")
            if info["rows"] // len(info["symbols"]) < 1437:
                raise ValueError("所选快照不足 1437 个交易日")
            if len(info["symbols"]) > 32:
                raise ValueError("单机训练池最多支持 31 只股票和基准证券")
            local = str(jobs.data_root() / "snapshots" / body.snapshot_id / "bars.parquet")
        if body.archive:
            from .history import research_inputs
            from .center_rights import archive
            archive("factor","training")

            local = str(research_inputs(jobs.data_root()))
        jid = jobs.submit(
            idempotency_key,
            body.epochs,
            body.offline,
            local,
            annual_cost_usd=body.annual_cost_usd,
            window=body.window,band_bp=body.band_bp,
            network=body.network,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    url = "/api/v1/jobs/" + jid
    response.headers["Location"] = url
    return {"id": jid, "url": url}


@api.get("/jobs")
def index():
    return jobs.jobs()


@api.get("/jobs/{jid}")
def details(jid: str):
    rows = jobs.jobs(jid)
    if not rows:
        raise HTTPException(404, "任务不存在")
    return rows[0]


@api.post("/jobs/{jid}/cancel")
def cancel(jid: str):
    if not jobs.cancel(jid):
        raise HTTPException(409, "无可取消的任务")
    return {"id": jid, "state": "cancelled"}


@api.post("/jobs/{jid}/training/{action}")
def training_control(jid:str,action:str):
    try:
        return jobs.training_control(jid,action)
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from exc


def checked(rid):
    if re.fullmatch("[0-9a-f]{32}", rid):
        with jobs.connect() as db:
            exists = jobs.sql(
                db, "SELECT id FROM jobs WHERE run_id=? AND state='done'", (rid,)
            ).fetchone()
        if exists:
            try:
                return jobs.sealed_report(rid)
            except ValueError:
                raise HTTPException(
                    409, "实验校验失败，已阻止读取，请复核来源"
                ) from None
    raise HTTPException(404, "未找到已完成的运行")


def folder(rid):
    checked(rid)
    return jobs.data_root() / "runs" / rid


@api.get("/snapshots/{sid}")
def snapshot(sid: str):
    path = jobs.data_root() / "snapshots" / sid / "manifest.json"
    if not re.fullmatch("[0-9a-f]{20}", sid) or not path.is_file():
        raise HTTPException(404, "快照不存在")
    return load(path)


@api.get("/snapshots/{sid}/bars")
def snapshot_bars(sid: str, symbol: str, limit: int = 64):
    """Read only a verified research snapshot. Preserve the original prices."""
    from .data import reopen

    if not re.fullmatch(r"[a-f0-9]{20}", sid) or not 1 <= limit <= 252:
        raise HTTPException(422, "请选择有效快照和 1 至 252 个交易日")
    try:
        frame, meta = reopen(jobs.data_root(), sid)
    except FileNotFoundError:
        raise HTTPException(404, "快照不存在") from None
    except (KeyError, ValueError, OSError):
        raise HTTPException(409, "快照校验未通过") from None
    if symbol not in meta["symbols"]:
        raise HTTPException(404, "标的不在此快照中")
    recent = frame.loc[frame.symbol == symbol].sort_values("date").tail(limit)
    return json.loads(recent.to_json(orient="records", date_format="iso"))


@api.get("/research/stability")
def stability_study():
    from . import stability_view

    try:
        return stability_view.summary()
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(409, "动态研究证据不完整，已停止展示") from exc


@api.get("/research/stability/predictions")
def stability_predictions(day: str | None = None):
    from . import stability_view

    if day is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise HTTPException(422, "日期格式错误")
    try:
        return stability_view.batch(day)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(409, "当天无可用预测或研究证据校验失败") from exc


@api.get("/research/operating-costs")
def operating_costs(run: str | None = None):
    from .opex import annual, compare, coverage

    report = checked(run) if run else None
    try:
        with jobs.connect() as db:
            result = annual(db, utc())
            if report and report["protocol"].get("competition") == "AFQ-12":
                dates = report["backtest"]["dates"]
                costs = coverage(db, dates[0], dates[-1])
                result["historical"] = compare(report, costs)
            return result
    except ValueError as error:
        raise HTTPException(409, "运营台账或历史对照不完整") from error


@api.get("/workbench")
def workbench(request: Request):
    from .profit_watch import tasks
    from .execution import CORE
    from .policy import VERSION
    from .validation_protocol import LONG_TERM

    from automation.gate import age as worker_age, current_rule
    with jobs.connect() as db:
        try:
            stamp = load(jobs.data_root() / "worker.json")["time"]
            now = time.time()
            age = (worker_age(current_rule(db), now, stamp)
                   if type(stamp) in (int, float) and 0 < stamp <= now else None)
        except (OSError, ValueError, TypeError, KeyError, OverflowError, SyntaxError):
            age = None
        active = jobs.sql(
            db,
            "SELECT 1 FROM jobs WHERE state='running' AND lease>? LIMIT 1",
            (time.time(),),
        ).fetchone()
        registry = jobs.sql(
            db,
            """SELECT m.run_id,m.state,m.version,m.reason FROM model_registry m
                   JOIN jobs j ON m.run_id=j.run_id ORDER BY j.created_at DESC LIMIT 50""",
        ).fetchall()
        profit_feedback = tasks(db,"AI模型训练中心")
    return {
        "market": rooms.current.get().market,
        "currency": rooms.current.get().currency,
        "profit_feedback": profit_feedback,
        "role": request.state.role,
        "version": app.version,
        "protocol": VERSION,
        "storage": "PostgreSQL" if os.environ.get("AFQ_DB_HOST") else "SQLite",
        "free_bytes": resources.native.free_bytes(jobs.data_root()),
        "worker_age": age,
        "active_lease": bool(active),
        "python": sys.version.split()[0],
        "rust": bool(CORE),
        "required_days": LONG_TERM,
        "registry": [dict(row) for row in registry],
    }


@api.get("/workbench/audit")
def workbench_audit():
    # Notes can contain lease tokens and client-supplied text. Keep them private.
    with jobs.connect() as db:
        return [
            dict(row)
            for row in jobs.sql(
                db,
                "SELECT at_utc,job_id,action FROM audit ORDER BY at_utc DESC LIMIT 100",
            )
        ]


@api.get("/operations")
def operations():
    return resources.status(jobs.data_root())


@api.get("/data/dynamic")
def dynamic_results():
    from .dynamic import summary

    try:
        return summary(jobs.data_root())
    except (OSError, ValueError, KeyError) as exc:
        raise HTTPException(409, "动态研究结果不完整或校验未通过") from exc


@api.get("/data/dynamic/day")
def dynamic_day(day: str, as_of: str, size: int | None = None):
    from .dynamic import day_asof

    try:
        return day_asof(jobs.data_root(), day, as_of, size)
    except (OSError, ValueError, KeyError, TypeError):
        raise HTTPException(409, "动态样本不可用，请核对日期、股票池或摘要") from None


def training_restriction(meta=None):
    """Explain known source restrictions. Submission still checks all lineage and quality."""
    from . import center_rights

    try:
        purposes = ("training", "factor", "validation")
        if meta is None:
            center_rights.archive(*purposes)
        else:
            center_rights.snapshot(meta, *purposes)
    except (ValueError, TypeError, KeyError, AttributeError):
        return "训练、因子或验证用途未获完整授权"
    return None


@api.get("/history")
def history():
    path = jobs.data_root() / "history" / "latest.json"
    if not path.is_file():
        return {"available": False}
    return dict(load(path), available=True, training_restriction=training_restriction())


@api.get("/quality-issues")
def issues():
    files = sorted(
        (jobs.data_root() / "quarantine").glob("*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return [dict(id=p.stem, error=load(p).get("error", "需复核")) for p in files[:50]]


@api.get("/model-center")
def model_center_summary():
    from .model_center import overview
    return overview()


@api.get("/model-center/training/live")
def training_live():
    from .model_runtime import live
    return live()


@api.get("/model-center/training/events")
async def training_events(request: Request):
    from fastapi.responses import StreamingResponse
    from .model_runtime import live

    async def generate():
        # Close an idle stream and periodically reauthenticate active subscribers.
        # No database connection is held during a network write or sleep.
        for _ in range(60):
            if not rooms.stream_valid(request) or await request.is_disconnected():
                break
            state = await run_in_threadpool(live)
            yield "event: training\ndata: " + json.dumps(state, allow_nan=False) + "\n\n"
            if not state["task"]:
                break
            await asyncio.sleep(3)

    return StreamingResponse(generate(), media_type="text/event-stream",
        headers={"Cache-Control":"no-store", "X-Accel-Buffering":"no"})


@api.get("/model-center/training/{jid}/metrics")
def training_metrics(jid: str):
    from .model_runtime import epoch_history
    with jobs.connect() as db:
        row = jobs.sql(db, "SELECT state,owner,run_id FROM jobs WHERE id=?", (jid,)).fetchone()
        if not row:
            raise HTTPException(404, "训练任务不存在")
        attempt = row["run_id"] or row["owner"]
        if not attempt:
            last = jobs.sql(db, """SELECT attempt FROM model_training_epochs
                WHERE job_id=? ORDER BY recorded_at DESC LIMIT 1""", (jid,)).fetchone()
            attempt = last["attempt"] if last else None
        return dict(id=jid, state=row["state"], epochs=epoch_history(db,jid,attempt))


@api.get("/model-center/readiness")
def model_readiness():
    from .model_readiness import inspect_training
    return inspect_training()


@api.get("/model-center/quality")
def model_quality(rid:str, horizon:int=20, scope:str="historical", window:int=60,
                  regime:int=-1, compare:str|None=None):
    from .model_quality import quality
    report = checked(rid)
    previous = (report if rid==compare else checked(compare)) if compare else None
    try:
        result = quality(report,horizon,scope,window,regime,previous)
        with jobs.connect() as db:
            row = jobs.sql(db, "SELECT state,version,reason FROM model_registry WHERE run_id=?", (rid,)).fetchone()
        return dict(result, registration=dict(row) if row else None)
    except (ValueError,OSError,KeyError,AssertionError,TypeError,ArithmeticError) as exc:
        raise HTTPException(409,str(exc) if isinstance(exc,ValueError) else "模型质量证据无法复核") from exc


@api.get("/models/{rid}/diagnostics")
def model_diagnostics(rid:str,horizon:int=20,scope:str="historical",symbol:str|None=None):
    from .model_center import diagnostics
    try:
        return diagnostics(checked(rid),horizon,scope,symbol)
    except (ValueError,OSError,KeyError) as exc:
        raise HTTPException(409,str(exc) if isinstance(exc,ValueError) else "诊断证据不可用") from exc


@api.get("/models/{rid}")
def models(rid: str):
    return checked(rid)["models"]


@api.get("/evaluations/{rid}")
def evaluate(rid: str):
    return checked(rid)


@api.get("/paper/{rid}/ledger")
@api.get("/paper/ledger")
def ledger(rid: str):
    result = load(folder(rid) / "paper-ensemble.json")
    result.pop("ledger", None)
    return result


@api.get("/risk/decisions")
def decisions(rid: str):
    return ledger(rid)["decisions"]


@api.get("/paper/orders/{oid}")
def order(oid: str, rid: str):
    for event in ledger(rid)["events"]:
        if event.get("id") == oid:
            return event
    raise HTTPException(404, "订单不存在")


@api.get("/models/{rid}/forecasts")
def model_forecasts(rid:str,horizon:int=5,day:str|None=None,variant:str="primary"):
    from .forecast_view import view
    if variant not in ("primary","incremental","forward") or (day and not re.fullmatch(r"\d{4}-\d{2}-\d{2}",day)):
        raise HTTPException(422,"预测来源或日期无效")
    try:
        return view(checked(rid),horizon,day,variant)
    except (ValueError,OSError,KeyError) as exc:
        raise HTTPException(409,str(exc) if isinstance(exc,ValueError) else "预测数据无法复核") from exc


@api.get("/predictions/{pid}/trace")
def trace(pid: str):
    out = folder(pid.split("-")[0])
    forecast, actual = paper_api.lookup_forecast(pid)
    if pid.endswith("-forward") and forecast:
        from .data import reopen
        from .learning import inputs

        data, _ = reopen(jobs.data_root(), forecast["snapshot"])
        panel, names, x, _ = inputs(data,load(out/"protocol.json").get("learning"))
        symbol = forecast["symbol"]
        i = panel["close"].index.get_loc(forecast["decision"])
        j = list(panel["close"].columns).index(symbol)
        raw = json.loads(
            data[(data.symbol == symbol) & (data.date == forecast["decision"])].to_json(
                orient="records", date_format="iso"
            )
        )[0]
        with jobs.connect() as db:
            event_rows = jobs.sql(
                db,
                "SELECT body FROM paper_days WHERE run_id=? AND day>=? ORDER BY day LIMIT 2",
                (out.name, forecast["decision"]),
            ).fetchall()
        events = [
            e
            for row in event_rows
            for e in json.loads(row["body"])["events"]
            if e["decision"] == forecast["decision"]
            and e.get("symbol", symbol) == symbol
        ]
        forecast.update(observed_return=None, ready_at=None)
        if actual:
            forecast.update({k: v for k, v in actual.items() if k != "snapshot"})
            forecast["outcome_snapshot"] = actual["snapshot"]
        return dict(
            prediction=forecast,
            events=events,
            decision=json.loads(event_rows[0]["body"]).get("decision")
            if event_rows
            else None,
            raw=raw,
            factors=dict(zip(names, x[i, j].tolist())),
        )
    with duckdb.connect(config={"threads": 2}) as conn:
        cursor = conn.execute(
            """SELECT p.*,o.entry,o.exit,o.ready_at,o.observed_return,o.error
             FROM read_parquet(?) p LEFT JOIN read_parquet(?) o USING(id) WHERE p.id=?""",
            [str(out / "predictions.parquet"), str(out / "outcomes.parquet"), pid],
        )
        record = cursor.fetchone()
        if record is None:
            raise HTTPException(404, "没有匹配的预测")
        pred = dict(zip([c[0] for c in cursor.description], record))
        if actual and pred["observed_return"] is None:
            pred.update({k: v for k, v in actual.items() if k != "snapshot"})
            pred["outcome_snapshot"] = actual["snapshot"]
    path = (
        "paper-incremental.json"
        if pred["model"] == "incremental"
        else "paper-ensemble.json"
        if pred["environment"] == "paper-replay"
        else "backtest-ensemble.json"
    )
    book = load(out / path)
    day = pred["decision"]
    decision = next((r for r in book["decisions"] if r["date"] == day), None)
    events = [
        e
        for e in book["events"]
        if e["decision"] == day and e.get("symbol", pred["symbol"]) == pred["symbol"]
    ]
    if not re.fullmatch("[a-f0-9]{20}", pred["snapshot"]):
        raise HTTPException(409, "快照引用无效")
    with duckdb.connect(config={"threads": 2}) as db:

        def read_row(path):
            cur = db.execute(
                "SELECT to_json(t) FROM read_parquet(?) t WHERE t.symbol=? AND t.date=CAST(? AS DATE)",
                [str(path), pred["symbol"], day],
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(409, "未找到快照或特征记录")
            return json.loads(row[0])

        raw = read_row(jobs.data_root() / "snapshots" / pred["snapshot"] / "bars.parquet")
        factors = read_row(out / "features.parquet")
    return dict(
        prediction=pred, decision=decision, events=events, raw=raw, factors=factors
    )


def import_csv(payload, source):
    sid = digest(source.encode() + b"\x00" + payload)
    base = jobs.data_root() / "imports" / sid
    path = base / (sid[:16] + ".csv")
    if not (base / "source.json").is_file():
        save(
            base / "source.json",
            dict(
                source=source,
                sha256=digest(payload),
                declared=True,
                currency=rooms.current.get().currency,
                timezone=rooms.current.get().zone,
                price_basis="unadjusted",
                ingested_at=utc(),
            ),
        )
    atomic(path, payload)
    try:
        _, meta = create_snapshot(jobs.data_root(), path, True)
        return meta
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError) as exc:
        msg = (
            str(exc)[:140]
            if isinstance(exc, ValueError)
            else "请检查列名、类型、日期及数值"
        )
        save(
            jobs.data_root() / "quarantine" / (sid[:16] + ".json"),
            dict(time=utc(), error=msg, source=source),
        )
        raise HTTPException(422, "导入失败 · " + msg) from None


@api.post("/imports", status_code=201)
async def upload(request: Request, source: str, declared: bool = False):
    if not declared or not re.fullmatch(r"[\w .·（）()-]{2,96}", source.strip()):
        raise HTTPException(
            422, "请登记来源并确认本地研究授权。名称仅限中英文、数字、空格和常用分隔符"
        )
    if request.headers.get("content-type", "").split(";")[0] != "text/csv":
        raise HTTPException(415, "工作台仅接收 UTF-8 CSV 文件")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 16 * 1024**2:
            raise HTTPException(413, "网页导入上限为 16 MB，大文件使用本地导入命令")
        data.extend(chunk)
    if not data or b"\0" in data or data.count(b"\n") > 250001:
        raise HTTPException(422, "仅支持非空 CSV，最多 25 万行")
    return await run_in_threadpool(import_csv, bytes(data), source.strip())


class Dataset(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    snapshot_id:str=Field(pattern="^[0-9a-f]{20}$")
    start:str=Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    end:str=Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    symbols:list[str]=Field(min_length=3,max_length=31)


@api.post("/training-datasets",status_code=201)
def training_dataset(request:Dataset):
    from .data import reopen
    from .trials import protected
    from datetime import date
    try:
        start,end=date.fromisoformat(request.start),date.fromisoformat(request.end)
        if start>=end or protected(request.start,request.end):
            raise ValueError("区间无效或与独立终检重叠")
        frame,meta=reopen(jobs.data_root(),request.snapshot_id)
        from .center_rights import snapshot as require_snapshot
        require_snapshot(meta,"factor","training")
        symbols=sorted(set(request.symbols))
        if (len(symbols)!=len(request.symbols) or room_context.get().benchmark in symbols or
            not set(symbols)<=set(meta["symbols"]) or request.start<meta["start"] or request.end>meta["end"]):
            raise ValueError("请选择来源快照内的日期和互不重复的股票，基准证券自动保留")
        subset=frame.loc[frame.symbol.isin([*symbols,room_context.get().benchmark]) & frame.date.between(request.start,request.end)]
        if subset.date.nunique()<1437:
            raise ValueError("截取后不足 1437 个完整交易日")
        binding=dict(parent=request.snapshot_id,sha256=meta["sha256"],start=request.start,end=request.end,symbols=symbols)
        buf=subset.to_parquet(index=False)
        file=jobs.data_root()/"training-inputs"/digest(buf)/"slice.parquet"
        if not file.exists():
            atomic(file,buf)
        if digest(file.read_bytes())!=digest(buf):
            raise ValueError("训练输入已变更")
        _,result=create_snapshot(jobs.data_root(),file,True,dataset=binding)
        return result
    except (ValueError,KeyError,OSError) as exc:
        raise HTTPException(409,str(exc) if isinstance(exc,ValueError) else "来源快照不可用") from exc


@api.get("/snapshots")
def snapshots():
    manifests = sorted(
        (jobs.data_root() / "snapshots").glob("*/manifest.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return [
        {
            k: m.get(k)
            for k in (
                "snapshot",
                "created",
                "source",
                "start",
                "end",
                "rows",
                "symbols",
                "point_in_time",
                "quality",
            )
        }
        | {"training_restriction": training_restriction(m)}
        for m in map(load, manifests[:50])
    ]


@api.get("/evaluations/{rid}/attribution")
def attribution(rid: str):
    from .analytics import period

    report = checked(rid)
    try:
        return {
            phase: period(report[phase], jobs.data_root() / "runs" / rid, phase)
            for phase in ("backtest", "paper")
        }
    except (ValueError, KeyError, OSError, TypeError):
        raise HTTPException(409, "账本不足或收益无法复算") from None


@api.get("/evaluations/{rid}/evidence")
def evidence(rid: str):
    report = checked(rid)
    out = jobs.data_root() / "runs" / rid
    metrics = load(out / "backtest-ensemble.json")
    account = load(out / "paper-ensemble.json")
    denied = [item for item in metrics["events"] if item["status"] == "rejected"]
    return dict(
        rejected=denied,
        models=[
            {
                k: m[k]
                for k in (
                    "model",
                    "best_epoch",
                    "parameters",
                    "boundaries",
                    "parent",
                    "calibrated",
                )
            }
            for m in report["models"]
        ],
        cash=account["cash_usd"],
        positions=account["positions"],
        ledger_ok=report["reconciled"],
        instruments=[t for t in report["snapshot"]["symbols"] if t != room_context.get().benchmark],
        report=(out / "report.md").read_text(encoding="utf8"),
        snapshot=report["snapshot"]["snapshot"],
    )


api.include_router(ai_api.router)
api.include_router(runtime_api.router)
api.include_router(autonomous_api.router)
api.include_router(profit_api.router)
api.include_router(backtest_api.router)
api.include_router(strategy_api.router)
api.include_router(portfolio_view.router)
api.include_router(validation_kpis.router)
api.include_router(factor_api.router)
api.include_router(sim_api.router)
api.include_router(paper_api.router)
api.include_router(auto_api.router)
api.include_router(center_api.router)
api.include_router(data_browser.router)
api.include_router(browser_management.router)
api.include_router(browser_export.router)
api.include_router(center_bars.router)
app.include_router(local_login.router)
app.include_router(spaces.router)
app.include_router(api)
dist = Path(__file__).resolve().parents[1] / "web" / "dist"


class WorkspaceFiles(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if path in (".", "", "index.html"):
            # Always revalidate the entry point after deploying a new asset bundle.
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response


if dist.is_dir():
    app.mount("/", WorkspaceFiles(directory=dist, html=True), name="web")
