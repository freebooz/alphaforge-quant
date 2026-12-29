"""Exercise the actual pending candidate with synthetic events in networkless containers.

Run from the project root with python -m scripts.test-ledger-shadow.
Does not submit a task, write evidence, update a model, or modify application accounts.
"""

import copy
import json
import subprocess

from automation import executor
from automation.contracts import encode, sha

READ_CANDIDATE = """
from afq import jobs
from automation import ledger_shadow as shadow
from automation.contracts import encode
with jobs.connect() as db:
    db.execute("SET TRANSACTION READ ONLY")
    row=shadow._candidate(db)
    if not row or shadow._validate(db,row) != "READY":
        raise ValueError("NO_ELIGIBLE_CANDIDATE")
    print(encode(dict(source=row["artifact"],digest=row["digest"],release=row["id"])))
"""

CREATE_FIXTURE = """
from afq import jobs, sim_store
from automation.ledger_shadow import _read
from automation.contracts import encode
from tests.test_simulation import book,tick
jobs.migrate()
with jobs.connect() as db:
    engine=book()
    engine.place("AAPL",True,10)
    tick(engine,2,volume=10000)
    sim_store.save(db,engine)
    print(encode(_read(db)))
"""


def main():
    pending = json.loads(
        subprocess.check_output(
            executor.COMPOSE[:-2] + ["-c", READ_CANDIDATE], timeout=35
        )
    )
    image, cmd = executor.test_container()
    snapshot = json.loads(
        subprocess.check_output(cmd + ["-c", CREATE_FIXTURE], timeout=155)
    )
    if sha(pending["source"]) != pending["digest"] or not snapshot["events"]:
        raise ValueError("UNBOUND_SHADOW")
    tests = []
    for case in (
        "clean",
        "INITIAL.occurred",
        "INITIAL.event_key",
        "FILL.occurred",
        "FILL.event_key",
    ):
        data = copy.deepcopy(snapshot)
        if case != "clean":
            kind, field = case.split(".")
            row = next(r for r in data["events"] if r["kind"] == kind)
            row[field] = "invalid"
        check = executor.compare_ledger(
            dict(
                source=pending["source"],
                snapshot=data,
                summary=dict(
                    artifact_digest=pending["digest"], snapshot_digest=sha(encode(data))
                ),
            )
        )
        before, after = check["stable"], check["candidate"]
        if (
            image != check["image"]
            or not before["verified"]
            or (case == "clean" and (before != after or before["fills"] != 1))
            or (case != "clean" and after["verified"])
        ):
            raise ValueError("UNEXPECTED_REPLAY_" + case)
        tests.append(
            dict(
                case=case,
                stable_verified=before["verified"],
                candidate_verified=after["verified"],
            )
        )
    print(
        encode(
            dict(
                kind="ISOLATED_SYNTHETIC_ONLY",
                image=image,
                release=pending["release"],
                digest=pending["digest"],
                tests=tests,
                forward_credit=False,
            )
        )
    )


if __name__ == "__main__":
    main()
