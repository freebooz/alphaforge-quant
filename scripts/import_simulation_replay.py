"""Copy verified isolated replay histories for read-only display. Never promote or replace."""

from pathlib import Path
import sqlite3
import sys

from afq import jobs
from afq.sim_store import read, reconcile, lock


def restore(source):
    src = sqlite3.connect(Path(source).resolve().as_uri() + "?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    try:
        with jobs.connect() as db:
            lock(db)
            rows = src.execute("SELECT * FROM sim_accounts").fetchall()
            if not rows or any(row["mode"] != "replay" for row in rows):
                raise ValueError("只接收隔离回放")
            for row in rows:
                b = read(row)
                reconcile(src, b)
                exists = jobs.sql(
                    db, "SELECT * FROM sim_accounts WHERE id=?", (b["id"],)
                ).fetchone()
                if exists:
                    if exists["checksum"] != row["checksum"]:
                        raise ValueError("同标识回放已存在，禁止覆盖")
                else:
                    jobs.sql(
                        db, "INSERT INTO sim_accounts VALUES(?,?,?,?,?,?)", tuple(row)
                    )
                    for table, count in [("sim_events", 9), ("sim_feedback", 4)]:
                        query = (
                            "INSERT INTO "
                            + table
                            + " VALUES("
                            + ",".join(["?"] * count)
                            + ")"
                        )
                        records = src.execute(
                            "SELECT * FROM " + table + " WHERE account=?", (b["id"],)
                        )
                        if isinstance(db, sqlite3.Connection):
                            db.executemany(query, records)
                        else:
                            with db.cursor() as cursor:
                                cursor.executemany(
                                    query.replace("?", "%s"),
                                    [tuple(r) for r in records],
                                )
                current = read(
                    jobs.sql(
                        db, "SELECT * FROM sim_accounts WHERE id=?", (b["id"],)
                    ).fetchone()
                )
                print(b["id"], reconcile(db, current)["nav"])
    finally:
        src.close()


if __name__ == "__main__":
    restore(sys.argv[1])
