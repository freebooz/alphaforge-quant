"""Run only in a disposable, networkless container with a temporary database."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from afq import jobs, sim_store
from tests.test_simulation import book, tick


def run():
    with TemporaryDirectory() as tmp:
        jobs.ROOT = Path(tmp)
        jobs.migrate()
        checks = {}
        with jobs.connect() as db:
            engine = book()
            engine.place("AAPL", True, 10)
            tick(engine, 2, volume=10000)
            sim_store.save(db, engine)
            account = sim_store.read(
                db.execute("SELECT * FROM sim_accounts").fetchone()
            )
            assert sim_store.reconcile(db, account)["verified"]
            for kind in ("FILL", "INITIAL"):
                for column in ("occurred", "event_key"):
                    db.execute("SAVEPOINT corrupt")
                    assert (
                        db.execute(
                            f"UPDATE sim_events SET {column}=? WHERE kind=?",
                            ("invalid", kind),
                        ).rowcount
                        == 1
                    )
                    try:
                        sim_store.reconcile(db, account)
                    except ValueError:
                        checks[kind + "." + column] = True
                    else:
                        checks[kind + "." + column] = False
                    db.execute("ROLLBACK TO corrupt")
                    db.execute("RELEASE corrupt")
            assert sim_store.reconcile(db, account)["verified"]
        return checks


if __name__ == "__main__":
    print(json.dumps(run()))
