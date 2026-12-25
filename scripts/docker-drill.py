"""Isolated HTTP/automatic training, idempotence and PostgreSQL + files restore drill."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "alphaforge-quant-v12-verify"
SID = "b2f29d10c0101413344a"


def compose(project, *args, **kwargs):
    if not re.fullmatch(PROJECT + r"(-dr-[a-f0-9]{8})?", project):
        raise ValueError("Only the isolated project is supported")
    env = dict(
        os.environ,
        COMPOSE_PROJECT_NAME=project,
        AFQ_LEDGER_VOLUME=project + "_ledger",
        AFQ_RESEARCH_VOLUME=project + "_research",
        AFQ_IMAGE="alphaforge-quant:v12-verify",
        AFQ_ARCHIVE_POLL="0",
        AFQ_DEV_MODE="1",
    )
    return subprocess.run(
        ["docker", "compose", "-p", project, *args],
        env=env,
        cwd=ROOT,
        timeout=600,
        check=True,
        **kwargs,
    )


class ContainerHTTP(httpx.BaseTransport):
    """Send the HTTP request over docker exec stdin to the isolated API loopback."""

    def __init__(self, project):
        self.project = project

    def handle_request(self, request):
        bridge = """
import http.client,json,sys
method,path,headers=json.loads(sys.stdin.buffer.readline())
body=sys.stdin.buffer.read()
conn=http.client.HTTPConnection('127.0.0.1',8000,timeout=90)
conn.request(method,path,body,headers)
response=conn.getresponse()
out=sys.stdout.buffer
out.write(json.dumps([response.status,response.getheaders()]).encode()+b'\\n')
out.write(response.read())
"""
        headers = {"Content-Type": request.headers.get("content-type", "application/json")}
        if "idempotency-key" in request.headers:
            headers["Idempotency-Key"] = request.headers["idempotency-key"]
        first = json.dumps([request.method, request.url.raw_path.decode("ascii"), headers])
        result = compose(
            self.project, "exec", "-T", "api", "python", "-c", bridge,
            input=first.encode() + b"\n" + request.read(), stdout=subprocess.PIPE,
        )
        line, body = result.stdout.split(b"\n", 1)
        status, fields = json.loads(line)
        return httpx.Response(status, headers=fields, content=body)


def endpoint(project):
    config = json.loads(compose(project, "config", "--format", "json", stdout=subprocess.PIPE).stdout)
    if any(s.get("ports") for s in config["services"].values()):
        raise ValueError("The verification project cannot publish any ports")
    return "http://127.0.0.1:8000"


def up(project, *services):
    compose(
        project,
        "up",
        "-d",
        "--no-build",
        "--pull",
        "never",
        "--wait",
        "--wait-timeout",
        "240",
        *services,
    )


def train(base):
    sys.path.insert(0, str(ROOT))
    from afq.data import reopen

    bars, meta = reopen(ROOT / "afq-data", SID)
    if not meta["point_in_time"] or meta["rows"] != 21350:
        raise ValueError("The frozen archive is unavailable")
    with httpx.Client(transport=ContainerHTTP(PROJECT), base_url=base + "/api/v1/", trust_env=False, timeout=90) as c:
        old = c.get("automation").raise_for_status().json()
        if old["configured"] and old["source"] != "V12-archive":
            raise ValueError("Foreign plan in verification workspace")
        sample = bars.to_csv(index=False).encode()
        r = c.post(
            "imports?declared=true&source=V12-archive",
            content=sample,
            headers={"Content-Type": "text/csv"},
        )
        if not r.is_success:
            raise RuntimeError(r.text[:300])
        sid = r.json()["snapshot"]
        plan = dict(snapshot_id=sid, source="V12-archive", epochs=1, every=20)
        for _ in range(2):
            state = c.post("automation/start", json=plan).raise_for_status().json()
            assert not state["live_trading"] and state["seed"] == sid
        deadline = time.monotonic() + 1200
        while not state["run"]:
            task = state.get("training") or {}
            if (
                task.get("state") in ("cancelled", "failed")
                or time.monotonic() > deadline
            ):
                raise RuntimeError(str(task.get("note") or state["note"]))
            time.sleep(4)
            state = c.post("automation/tick").raise_for_status().json()
        assert len(c.get("jobs").raise_for_status().json()) == 1
        return state["run"]


def verify(project, rid):
    base = endpoint(project)
    with httpx.Client(transport=ContainerHTTP(project), base_url=base, trust_env=False, timeout=90) as c:

        def get(path):
            return c.get("/api/v1/" + path).raise_for_status().json()

        health = c.get("/health/ready").raise_for_status().json()
        assert (
            health["ready"]
            and not health["live_trading"]
            and health["environment"] == "paper"
        )
        assert "afq-workbench" in c.get("/").raise_for_status().text
        assert (
            get("workbench")["version"] == "1.2.0"
            and get("workbench")["storage"] == "PostgreSQL"
        )
        assert get("automation")["run"] == rid
        report = get("evaluations/" + rid)
        assert (
            report["reconciled"]
            and not report["live_enabled"]
            and report["competition"]["blockers"]
        )
        assert report["gate"]["status"] == "rejected"
        assert get("evaluations/" + rid + "/evidence")["ledger_ok"]
        assert get("research/trials")["attempts"] == 1 and len(get("jobs")) == 1
        account = get("paper/" + rid + "/forward")
        assert (
            account["managed"]
            and not account["qualified_days"]
            and not account["outstanding"]
        )
        assert account["cash_cents"] == 10000000 and not any(
            account["positions"].values()
        )
        assert not account["live_trading"] and not account["global_stop"]["frozen"]
        refused = c.post(
            "/api/v1/training-runs",
            headers={"Idempotency-Key": "live-refused"},
            json={"live": True},
        )
        assert refused.status_code == 422 and any(
            error["loc"] == ["body", "live"] and error["type"] == "extra_forbidden"
            for error in refused.json()["detail"]
        )
        assert (
            c.post(
                "/api/v1/models/" + rid + "/review",
                json={"target": "paper", "version": 0, "reason": "test"},
            ).status_code
            == 403
        )
        evidence = {
            "report": report,
            "account": account,
            "book": get("paper/" + rid + "/ledger"),
        }
        summary = dict(
            run=rid,
            rows=report["snapshot"]["rows"],
            paper_fills=report["paper"]["strategies"]["ensemble"]["metrics"]["trades"],
            account_cash_cents=account["cash_cents"],
            qualified=account["qualified_days"],
            verdict=report["gate"]["status"],
            live=False,
            sha256=hashlib.sha256(
                json.dumps(evidence, sort_keys=True).encode()
            ).hexdigest(),
        )
        print("HTTP verified", project, base, summary, flush=True)
        return summary


def backup(folder):
    with (folder / "ledger.dump").open("xb") as f:
        compose(
            PROJECT, "exec", "-T", "db", "pg_dump", "-U", "afq", "-Fc", "afq", stdout=f
        )
    with (folder / "research.tar").open("xb") as f:
        compose(
            PROJECT,
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "worker",
            "tar",
            "-C",
            "/var/lib/afq",
            "--exclude=./worker.json",
            "-cf",
            "-",
            ".",
            stdout=f,
        )
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in folder.iterdir()
        if p.is_file()
    }


def restore(folder, hashes, rid, reference):
    dest = PROJECT + "-dr-" + uuid4().hex[:8]
    for name, expected in hashes.items():
        if hashlib.sha256((folder / name).read_bytes()).hexdigest() != expected:
            raise ValueError("Backup mismatch")
    existing = subprocess.check_output(
        ["docker", "volume", "ls", "--format", "{{.Name}}"], text=True
    ).splitlines()
    if any(name.startswith(dest + "_") for name in existing):
        raise ValueError("Recovery requires new volumes")
    up(dest, "db")
    with (folder / "ledger.dump").open("rb") as f:
        compose(
            dest,
            "exec",
            "-T",
            "db",
            "pg_restore",
            "-U",
            "afq",
            "-d",
            "afq",
            "--no-owner",
            "--no-acl",
            "--single-transaction",
            stdin=f,
        )
    with (folder / "research.tar").open("rb") as f:
        compose(
            dest,
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "worker",
            "tar",
            "-C",
            "/var/lib/afq",
            "-xf",
            "-",
            stdin=f,
        )
    up(dest)
    assert reference == verify(dest, rid)
    compose(dest, "stop")
    return dest


def main():
    if os.environ.get("COMPOSE_PROJECT_NAME") != PROJECT or not __debug__:
        raise ValueError("Use verify-docker.ps1 -Isolated with assertions enabled")
    folder = ROOT / ".dev" / "drills" / uuid4().hex
    folder.mkdir(parents=True)
    base = endpoint(PROJECT)
    rid = train(base)
    reference = verify(PROJECT, rid)
    # Stop this drill's two writers while taking the two-part copy.
    try:
        compose(PROJECT, "stop", "api", "worker")
        hashes = backup(folder)
    finally:
        up(PROJECT)
    compose(PROJECT, "restart", "api", "worker")
    up(PROJECT)
    assert verify(PROJECT, rid) == reference
    up(PROJECT)
    assert verify(PROJECT, rid) == reference
    dest = restore(folder, hashes, rid, reference)
    record = dict(
        checksums=hashes,
        verification=reference,
        restored_project=dest,
        primary=endpoint(PROJECT),
    )
    (folder / "verification.json").write_text(
        json.dumps(record, indent=2), encoding="utf8"
    )
    compose(
        PROJECT,
        "exec",
        "-T",
        "worker",
        "python",
        "-c",
        "from afq.data import save,utc;from afq.jobs import ROOT;save(ROOT/'backup-status.json',dict(verified_at=utc(),runs=1))",
    )
    print("Verified backup and restore", folder, flush=True)


if __name__ == "__main__":
    main()
