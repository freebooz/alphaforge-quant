"""Run via python -m scripts.recheck-completed on the local bridge account."""

from urllib.request import urlopen
import json
import subprocess
from automation import executor, gate
from automation.contracts import ROOT, encode, B, Evaluation, sha

URL = "http://127.0.0.1:8888/api/v1/autonomous"


def get(path=""):
    with urlopen(URL + path, timeout=10) as response:
        return json.load(response)


def main():
    entries = get()
    waiting = {
        t["id"]
        for t in entries["tasks"]
        if t["status"] in ("READY", "WAITING_FOR_RESOURCE") and t["kind"] == "BASELINE"
    }
    for e in entries["evidence"]:
        if e["kind"] != "INCIDENT" or e["task_id"] not in waiting:
            continue
        incident = get("/evidence/" + e["id"])
        if incident["reason"] != "NETWORK_UNAVAILABLE" or not incident["meta"].get(
            "turn_completed"
        ):
            continue
        folder = executor.RUNTIME / B / incident["run"]
        raw = (folder / "result/result.json").read_text(encoding="utf8")
        data = Evaluation.model_validate_json(raw)
        if data.execution_id != incident["run"] or data.affected_file not in gate.RULES:
            raise ValueError("MISMATCH")
        source = (folder / "work" / data.affected_file).read_text(encoding="utf8")
        if sha(source) != data.input_digest:
            raise ValueError("ARTIFACT_CHANGED")
        checks = executor.verify(
            {"kind": "BASELINE", "path": data.affected_file}, source, folder / "work"
        )
        payload = dict(incident=e["id"], raw=raw, checks=checks, run=data.execution_id)
        program = (ROOT / "reconcile.py").read_text(
            encoding="utf8"
        ) + "\nimport sys\nprint(reconcile(json.load(sys.stdin)))"
        subprocess.run(
            executor.COMPOSE[:-2] + ["-c", program],
            input=encode(payload).encode(),
            check=True,
            timeout=60,
        )
        waiting.remove(e["task_id"])


if __name__ == "__main__":
    main()
