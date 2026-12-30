"""Run from the project root after building web, using an isolated paper ledger."""

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time


def run(folder):
    sys.path.insert(0, str(Path.cwd()))
    os.environ.pop("AFQ_DB_HOST", None)
    os.environ.update(
        AFQ_DATA_DIR=folder,
        AFQ_DEV_MODE="1",
        AFQ_MODE="research",
        AFQ_OPENAI_ENABLED="0",
        AFQ_PUSH="0",
        AFQ_CENTER_ARCHIVE_DOWNLOAD="0",
        AFQ_FREE_SOURCES="",
        AFQ_ARCHIVE_POLL="0",
        AFQ_DELAYED_SIP="0",
        AFQ_PAPER_COMPARE_ACCOUNT="",
        AFQ_KPI_ISOLATED="1",
    )
    import uvicorn
    from afq import jobs, sim_store
    from afq.sim_engine import new_book, calendar
    from tests.test_simulation_v4 import account, tick, T
    from afq.api import app

    jobs.migrate()
    e = account(20_000_000)
    e.b["name"] = "技术验证模拟组合特别长的账户名称" * 3
    e.b["watch"] = ["AAPL", "SPY"]
    e.place("AAPL", True, 100)
    tick(e, 1, volume=30000)
    tick(e, 2, volume=90000)
    for i, (day, opened, close) in enumerate(calendar("2026-06-01")[:26]):
        at = max(T + 61000, opened + 3600000)
        e.advance(at)
        e.tick(
            dict(
                at=at,
                received=at,
                price=54000 + i * 17 + (-1) ** i * 3,
                volume=100000,
                key="s" + str(i),
                symbol="SPY",
                feed="iex",
            )
        )
        tick(e, at - T + 1, 10000 + 10 * i + (-1) ** i * 30)
        if i < 25:
            e.review()
    tick(e, at - T + 61000, 10290)
    e.log(
        "DECISION",
        "AAPL",
        signal={
            "id": "fixture",
            "approved": True,
            "delta": 5,
            "reason": "长期测试行情与数据来源核验记录" * 12,
            "expected_return": 0.0012,
            "probability": 0.63,
        },
    )
    f = new_book("b", "空账户", "manual", 3000000, T, watch=["SPY"])
    with jobs.connect() as db:
        sim_store.save(db, e)
        sim_store.save(db, f)
    from fastapi import FastAPI

    sandbox = FastAPI()

    @sandbox.post("/__test__/tick")
    def dispatch():
        tick(e, at - T + 121000, 10100)
        e.log(
            "OUTCOME",
            "AAPL",
            prediction_id="fixture",
            actual=-0.01,
            model="fixture-model",
            context=dict(
                probability=0.63,
                expected=0.0012,
                decision=e.b["day"],
                selected=True,
                version=7,
                horizon=1,
            ),
        )
        with jobs.connect() as db:
            sim_store.save(db, e, 1)
        return {"ok": True}

    @sandbox.post("/__test__/drawdown/{step}")
    def drawdown(step: int):
        # Drive the real matching, valuation and risk engine in this fixture only.
        assert step in (1, 2, 3)
        tick(e, at - T + 121000 + 61000 * step, (6750, 5250, 5250)[step - 1])
        with jobs.connect() as db:
            sim_store.save(db, e, step + 1)
        return {"ok": True}

    sandbox.mount("/", app)
    server = uvicorn.Server(
        uvicorn.Config(
            sandbox,
            host="127.0.0.1",
            port=0,
            lifespan="off",
            log_level="warning",
            timeout_graceful_shutdown=2,
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for i in range(300):
            if server.started:
                break
            time.sleep(0.03)
        assert server.started
        port = server.servers[0].sockets[0].getsockname()[1]
        result = subprocess.run(
            ["node", "web/simulation-kpi-acceptance.mjs"],
            env={**os.environ, "AFQ_KPI_PORT": str(port)},
            timeout=120,
        )
    finally:
        server.should_exit = True
        thread.join(5)
    return result.returncode


if __name__ == "__main__":
    Path(".dev/kpi5").mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=".dev/kpi5") as folder:
        sys.exit(run(folder))
