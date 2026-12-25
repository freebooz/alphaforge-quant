"""Exercise the deployed service through its loopback HTTP interface."""

import os
import time
from uuid import uuid4
import httpx


def smoke():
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

        headers = {"Idempotency-Key": uuid4().hex}

        def submit():
            r = client.post(
                "/api/v1/training-runs", headers=headers, json={"epochs": 1}
            )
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
        report = get("evaluations/" + rid)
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
    smoke()
