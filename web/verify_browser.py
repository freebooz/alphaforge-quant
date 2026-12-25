"""Check a built UI against an offline, migrated SQLite restore without a worker."""

import argparse
import hashlib
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time

import uvicorn
from starlette.responses import Response

WEB = Path(__file__).resolve().parent
sys.path.insert(0, str(WEB.parent))


def run_browser(app, script, env):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        # Disabling lifespan also disables both autonomous background loops.
        server = uvicorn.Server(
            uvicorn.Config(
                app, lifespan="off", log_level="warning", proxy_headers=False
            )
        )
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            for _ in range(150):
                if server.started:
                    break
                time.sleep(0.1)
            if not server.started:
                raise RuntimeError("本地只读验收服务启动失败")
            subprocess.run(
                ["node", script],
                cwd=WEB,
                env=dict(env, AFQ_URL=url),
                check=True,
                timeout=300,
            )
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            if thread.is_alive():
                raise RuntimeError("验收服务未能正常退出")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True, help="已迁移的离线恢复副本")
    parser.add_argument("--dist", type=Path, default=WEB.parent / ".dev/v12-ui-dist")
    args = parser.parse_args()
    data = args.data.resolve(strict=True)
    db = data / "jobs.db"
    if not db.is_file() or not (args.dist / "index.html").is_file():
        parser.error("缺少已迁移的 jobs.db 或前端构建产物 index.html")

    os.environ.pop("AFQ_COLD_CSV", None)
    os.environ.pop("AFQ_DB_HOST", None)
    os.environ.update(
        AFQ_MODE="paper", AFQ_ARCHIVE_POLL="0", AFQ_DATA_DIR=str(data), AFQ_DEV_MODE="1"
    )
    from afq import jobs
    from afq.access import TOKENS
    from afq.api import app, WorkspaceFiles

    if jobs.ROOT != data:
        raise RuntimeError("验收数据目录不匹配")
    app.router.routes[:] = [
        route for route in app.router.routes if getattr(route, "name", None) != "web"
    ]
    app.mount("/", WorkspaceFiles(directory=args.dist, html=True), name="web")

    @app.middleware("http")
    async def readonly(request, call_next):
        if request.method not in ("GET", "HEAD"):
            return Response(status_code=405)
        return await call_next(request)

    def checksum():
        with db.open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").digest()

    before = checksum()
    browser_env = {k: v for k, v in os.environ.items() if not k.startswith("AFQ_")}
    if "AFQ_CHROME" in os.environ:
        browser_env["AFQ_CHROME"] = os.environ["AFQ_CHROME"]
    run_browser(app, "acceptance.mjs", browser_env)
    os.environ["AFQ_DEV_MODE"] = "0"
    for role, name in TOKENS.items():
        key = secrets.token_hex(24)
        os.environ[name] = key
        browser_env["AFQ_TEST_" + role.upper()] = key
    run_browser(app, "roles.mjs", browser_env)
    if before != checksum():
        raise RuntimeError("验收期间 jobs.db 已变化，请检查是否使用了离线副本")
    print("Offline browser checks OK | jobs.db unchanged")


if __name__ == "__main__":
    main()
