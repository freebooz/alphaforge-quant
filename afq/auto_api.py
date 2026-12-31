"""Keep scheduling and trade decisions outside the transport layer."""

from typing import Literal

from fastapi import APIRouter, Request, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import rooms, automation, feeds, signals, market
from .paper_api import invoke

router = APIRouter()


class Start(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    network: str | None = Field(default=None,max_length=32)
    snapshot_id: str = Field(pattern="^[0-9a-f]{20}$")
    source: str = Field(min_length=2, max_length=80, pattern=r"^[\w.（）()·-]+$")
    epochs: int = Field(default=5, ge=1, le=50)
    every: int = Field(default=20, ge=5, le=252)
    annual_cost_usd: int | None = Field(None, ge=0, le=100000000)


class Action(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    version: int = Field(ge=0)
    action: Literal["pause", "continue", "retry", "train"]


class DayBatch(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    source: str = Field(min_length=2, max_length=64)
    symbols: list[str] = Field(min_length=1, max_length=12000)
    csv: str = Field(min_length=1, max_length=8 * 1024 * 1024)
    previous: str | None = Field(default=None, pattern="^[a-f0-9]{24}$")
    declared: Literal[True]


@router.get("/data/coverage/{market}")
def market_coverage(
    market: Literal["XSHE", "XSHG", "XNYS","XHKG"],
    source: str,
    start: str,
    end: str,
    as_of: str | None = None,
):
    from .partitions import coverage

    check_market(market)
    return invoke(coverage, market, source, start, end, as_of)


def check_market(market):
    room = rooms.current.get()
    if rooms.bound.get() and market != room.exchange and not (room.market == "CN" and market == "XSHE"):
        raise HTTPException(403, "不能跨市场访问分区")


@router.get("/data/partitions")
def partitions():
    from .partitions import catalog

    data = catalog()
    if rooms.bound.get():
        venues = ["XSHG", "XSHE"] if rooms.current.get().market == "CN" else [rooms.current.get().exchange]
        data["markets"] = venues
        data["partitions"] = [p for p in data["partitions"] if p["market"] in venues]
    return data


@router.get("/data/partitions/{sid}")
def partition(sid: str):
    from .partitions import inspect

    result = invoke(inspect, sid)
    check_market(result["manifest"]["market"])
    return result


@router.post("/data/partitions/{market}/{day}", status_code=201)
def publish(market: Literal["XSHG", "XSHE", "XNYS","XHKG"], day: str, body: DayBatch):
    check_market(market)
    from .partitions import publish as register

    return invoke(
        register,
        market,
        day,
        body.source,
        body.csv.encode("utf8"),
        body.symbols,
        body.previous,
    )


@router.get("/automation")
def status():
    return automation.status()


@router.get("/research/trials")
def trials():
    from .trials import summary

    return summary()


@router.post("/automation/start")
def start(body: Start):
    invoke(
        automation.start,
        body.snapshot_id,
        body.source,
        body.epochs,
        body.every,
        body.annual_cost_usd,
        body.network,
    )
    automation.tick()
    return automation.status()


@router.post("/automation/control")
def control(body: Action):
    return invoke(automation.control, body.version, body.action)


@router.post("/automation/tick")
def tick():
    market.request_retry()
    automation.tick()
    return automation.status()


@router.post("/automation/bars/{day}")
async def bars(day: str, source: str, request: Request):
    if request.headers.get("content-type", "").split(";")[0] != "text/csv":
        raise HTTPException(415, "仅接收 UTF-8 CSV")
    payload = bytearray()
    async for chunk in request.stream():
        if len(payload) + len(chunk) > feeds.MAX_BYTES:
            raise HTTPException(413, "每日行情上限 64 KiB")
        payload.extend(chunk)
    return await run_in_threadpool(invoke, feeds.publish, bytes(payload), day, source)


@router.get("/paper/{rid}/signals")
def current(rid: str):
    return invoke(signals.latest, rid)
