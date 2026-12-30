"""Authenticated control surfaces for scheduling and paper permissions."""

from typing import Literal
from fastapi import APIRouter, Request, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import jobs, runtime_control as runtime, trading_control as trading, forward
from .paper_api import invoke
from .sim_api import snapshot_read
from .runtime_events import events

router = APIRouter()
router.add_api_route("/runtime/events", events, methods=["GET"])


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Schedule(Strict):
    start: int = Field(ge=0, le=23)
    end: int = Field(ge=0, le=24)
    priority: int = Field(ge=1, le=9)


class Control(Strict):
    version: int = Field(ge=0)
    preset: Literal["all", "research", "monitor", ""] = ""
    settings: Schedule | None = None


class Trade(Strict):
    version: int = Field(ge=0)
    account: str = Field(default="", max_length=100)
    token: str = Field(default="", max_length=100)
    confirm: str = Field(default="", max_length=40)


@router.get("/runtime")
def overview():
    with jobs.connect() as db:
        snapshot_read(db)
        return runtime.overview(db)


@router.post("/runtime/{action}")
def system(
    request: Request,
    action: Literal["start", "pause", "resume", "stop", "drain", "preset"],
    body: Control,
):
    with jobs.connect() as db:
        invoke(
            runtime.change,
            db,
            request.state.role,
            body.version,
            action,
            "",
            None,
            body.preset,
        )
    return overview()


@router.post("/runtime/centers/{key}/{action}")
def center(
    request: Request,
    key: str,
    action: Literal["enable", "disable", "configure"],
    body: Control,
):
    if key not in runtime.NAMES:
        raise HTTPException(404, "未知中心")
    with jobs.connect() as db:
        invoke(
            runtime.change,
            db,
            request.state.role,
            body.version,
            action,
            key,
            body.settings.model_dump() if body.settings else None,
        )
    return overview()


@router.get("/trading/status")
def status():
    with jobs.connect() as db:
        snapshot_read(db)
        return trading.status(db)


@router.post("/trading/precheck")
def precheck(request: Request, body: Trade):
    with jobs.connect() as db:
        result = invoke(trading.check, db, body.account, request.state.role)
        jobs.audit(
            db,
            body.account,
            "trade-check",
            request.state.role + " · " + ("通过" if result["passed"] else "未通过"),
        )
        return result


@router.post("/trading/flatten-plan")
def flatten(body: Trade):
    with jobs.connect() as db:
        snapshot_read(db)
        return invoke(trading.flatten_plan, db, body.account)


@router.post("/trading/emergency")
def emergency(request: Request):
    # An emergency must still work from a stale or partially loaded page.
    for _ in range(3):
        stop = forward.stop_status()
        if stop["frozen"]:
            return stop
        try:
            return forward.emergency(
                stop["version"], "freeze", "全局紧急停止", request.state.role
            )
        except ValueError:
            if forward.stop_status()["version"] == stop["version"]:
                break
    raise HTTPException(409, "未确认紧急停止，请立即复核全局风控状态")


@router.post("/trading/{action}")
def trade_action(
    request: Request, action: Literal["enable", "disable", "reduce-only"], body: Trade
):
    with jobs.connect() as db:
        invoke(trading.change, db, request.state.role, action, body)
    return status()
