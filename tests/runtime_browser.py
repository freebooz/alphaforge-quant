"""Run python -m tests.runtime_browser [--portfolio] after the web build."""

import argparse
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import uvicorn


def portfolio_fixture(root):
    import pytest

    from .test_strategy_continuous import Plan, c, jobs, queue, study

    with pytest.MonkeyPatch.context() as patch:
        jid, meta, _, _ = study(Path(root), patch)
        with jobs.connect() as db:
            uid = c.register(db, jid, "rehearsal")
        assert c.run(uid, 300) == 182
        with jobs.connect() as db:
            other = queue.submit(
                db, Plan(snapshot=meta["snapshot"], population=3, generations=1)
            )
        assert queue.process()
        grants = os.environ["AFQ_DATA_GRANTS"]
    os.environ.update(
        AFQ_DATA_GRANTS=grants, AFQ_UI_BOOK=uid, AFQ_UI_STUDY=jid, AFQ_UI_OTHER=other
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--portfolio", action="store_true")
    args = parser.parse_args()
    if os.getenv("AFQ_DB_HOST"):
        raise RuntimeError("Only temporary SQLite databases are allowed")
    with tempfile.TemporaryDirectory(prefix="runtime-ui-") as root:
        os.environ.update(
            AFQ_DATA_DIR=root, AFQ_DEV_MODE="1", AFQ_RUNTIME_TEST="isolated"
        )
        from afq import jobs, sim_engine, sim_store
        from afq.api import WorkspaceFiles, app, dist

        assert jobs.ROOT == Path(root).resolve()
        # Pin this run to one Vite output while other builds replace web/dist.
        assets = shutil.copytree(dist, Path(root) / "web-dist")
        mount = next(route for route in app.routes if getattr(route, "name", None) == "web")
        mount.app = WorkspaceFiles(directory=assets, html=True)
        jobs.migrate()
        with jobs.connect() as db:
            jobs.audit(db, "training", "runtime-long", "示例" * 250)
            sim_store.save(
                db,
                sim_engine.new_book(
                    "abc",
                    "模拟账户" * 14,
                    "manual",
                    1000000,
                    int(time.time() * 1000),
                    watch=["AAPL"],
                ),
            )
        if args.portfolio:
            portfolio_fixture(root)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            os.environ["AFQ_URL"] = "http://127.0.0.1:" + str(sock.getsockname()[1])
            server = uvicorn.Server(
                uvicorn.Config(app, log_level="warning", lifespan="off")
            )
            thread = threading.Thread(
                target=server.run, kwargs={"sockets": [sock]}, daemon=True
            )
            thread.start()
            try:
                deadline = time.monotonic() + 20
                while not server.started:
                    if not thread.is_alive() or time.monotonic() > deadline:
                        raise RuntimeError("UI fixture could not start")
                    time.sleep(0.1)
                checks = (
                    ["portfolio", "strategy"]
                    if args.portfolio
                    else ["overview", "runtime"]
                )
                for check in checks:
                    subprocess.run(
                        ["node", f"web/{check}-acceptance.mjs"], check=True, timeout=150
                    )
            finally:
                server.should_exit = True
                thread.join(5)


if __name__ == "__main__":
    main()
