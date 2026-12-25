"""Exercise the deployed service through its loopback HTTP interface."""

import argparse
import os
import time
from uuid import uuid4
import httpx


def smoke(*, fixture=False, resume=None, read_only=False):
    origin = os.environ.get("AFQ_URL", "http://127.0.0.1:8000")
    if httpx.URL(origin).host not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("只允许本机验证")
    with httpx.Client(base_url=origin, trust_env=False, timeout=20) as client:
        state = client.get("/health/ready").raise_for_status().json()
        assert state["ready"]
        assert not client.get("/health/live").raise_for_status().json()["live_trading"]
        assert 'id="app"' in client.get("/").raise_for_status().text
        if state["login_required"]:
            assert client.get("/api/v1/jobs").status_code == 401
            client.headers["Authorization"] = "Bearer " + os.environ["AFQ_TOKEN"]
        else:
            assert client.get("/api/v1/jobs").status_code == 200

        def get(path):
            return client.get("/api/v1/" + path).raise_for_status().json()

        if read_only:
            assert get("workbench")["storage"] == "PostgreSQL"
            runs = [j["run_id"] for j in get("jobs") if j["state"] == "done"]
            if runs:
                rid = runs[0]
                report = get("evaluations/" + rid)
                assert report["run_id"] == rid and not report["live_enabled"]
                assert get("evaluations/" + rid + "/evidence")["snapshot"] == report["snapshot"]["snapshot"]
                get("paper/" + rid + "/ledger")
            print("HTTP OK | read only | completed experiments", len(runs))
            return

        headers = {"Idempotency-Key": uuid4().hex}
        params = {"epochs": 1}
        if fixture and not resume:
            from tests.test_pipeline import fixture as bars

            sample = bars(1450).to_csv(index=False).encode("utf8")
            snapshot = (
                client.post(
                    "/api/v1/imports?declared=true&source=docker-verification-fixture",
                    headers={"Content-Type": "text/csv"},
                    content=sample,
                )
                .raise_for_status()
                .json()
            )
            params.update(snapshot_id=snapshot["snapshot"], offline=True)
        if resume:
            if not any(
                j["run_id"] == resume and j["state"] == "done" for j in get("jobs")
            ):
                raise RuntimeError("重启后未找到已完成的实验")
            check_run(client, get, resume, init=False, require_account=True)
            return

        def submit():
            r = client.post("/api/v1/training-runs", headers=headers, json=params)
            assert r.status_code == 202, r.status_code
            return r.json()["id"]

        job = submit()
        assert job == submit()
        start = time.monotonic()
        while True:
            state = get("jobs/" + job)
            if state["state"] == "done":
                break
            if (
                state["state"] not in ("queued", "running")
                or time.monotonic() - start > 1200
            ):
                raise RuntimeError(state["note"])
            time.sleep(2)
        rid = state["run_id"]
        check_run(client, get, rid, init=fixture)


def check_run(client, get, rid, init, require_account=False):
    report = get("evaluations/" + rid)
    assert set(report["validation"]["costs"]) == {"0", "1", "2", "3"}
    assert not report["protocol"]["trial"]["historical_independent"]
    if init:
        client.post(
            "/api/v1/paper/" + rid + "/sync",
            json={"snapshot_id": report["snapshot"]["snapshot"]},
        ).raise_for_status()
    account = get("paper/" + rid + "/forward")
    if require_account or init:
        assert (
            account["initialized"]
            and account["snapshot"] == report["snapshot"]["snapshot"]
        )
        assert (
            not account["live_trading"]
            and not account["qualified_days"]
            and not account["outstanding"]
        )
    assert report["reconciled"] and not report["live_enabled"]
    book = get("paper/" + rid + "/ledger")
    event = next(e for e in book["events"] if e.get("quantity"))
    pid = "-".join([rid, event["decision"], event["symbol"]])
    trace = get("predictions/" + pid + "/trace")
    assert event in trace["events"] and trace["prediction"]["id"] == pid
    print(
        "HTTP OK |",
        rid,
        "| paper fills",
        book["metrics"]["trades"],
        "|",
        report["gate"]["status"],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", action="store_true")
    parser.add_argument("--resume")
    parser.add_argument("--read-only", action="store_true")
    opts = parser.parse_args()
    smoke(fixture=opts.fixture, resume=opts.resume, read_only=opts.read_only)
