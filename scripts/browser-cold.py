"""Launch a disposable local workspace and exercise first-use in Chrome."""

import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    with TemporaryDirectory() as temp, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        os.environ.pop("AFQ_DB_HOST", None)
        os.environ.update(AFQ_MODE="paper", AFQ_DATA_DIR=temp, AFQ_DEV_MODE="1")
        from afq.api import app, WorkspaceFiles
        from afq import jobs
        from tests.test_pipeline import fixture

        if build := os.getenv("AFQ_TEST_WEB_DIST"):
            dist = Path(build).resolve(strict=True)
            if not (dist / "index.html").is_file():
                raise FileNotFoundError(dist / "index.html")
            app.router.routes[:] = [
                route for route in app.router.routes if getattr(route, "name", None) != "web"
            ]
            app.mount("/", WorkspaceFiles(directory=dist, html=True), name="web")

        jobs.migrate()
        assert jobs.ROOT == Path(temp).resolve()
        sample = Path(temp) / "fixture.csv"
        fixture(1450).to_csv(sample, index=False)
        server = uvicorn.Server(
            uvicorn.Config(app, log_level="warning", proxy_headers=False)
        )
        web = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        stop = threading.Event()

        def worker():
            while not stop.wait(0.3):
                if jobs.run_one():
                    return

        work = threading.Thread(target=worker, daemon=True)
        web.start()
        work.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.1)
            assert server.started
            subprocess.run(
                ["node", "acceptance.mjs"],
                cwd=ROOT / "web",
                env=dict(
                    os.environ,
                    AFQ_URL=f"http://127.0.0.1:{sock.getsockname()[1]}",
                    AFQ_COLD_CSV=str(sample),
                ),
                timeout=300,
                check=True,
            )
            assert len(jobs.jobs()) == 1 and jobs.jobs()[0]["state"] == "done"
        finally:
            stop.set()
            server.should_exit = True
            web.join(timeout=5)
            work.join(timeout=160)


if __name__ == "__main__":
    main()
