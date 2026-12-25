"""One-time import of a verified, idle SQLite backup into empty Compose volumes."""
from pathlib import Path
from hashlib import file_digest
import json
import shutil
import sqlite3
from contextlib import closing
from psycopg import sql
from afq import jobs

source = Path("/backup")
root = jobs.ROOT


def check(path, expected):
    with path.open("rb") as f:
        if file_digest(f, "sha256").hexdigest() != expected:
            raise ValueError(f"File checksum mismatch: {path.name}")


def migrate():
    files = json.loads((source / "backup.json").read_bytes())["files"]
    check(source / "jobs.db", files["jobs.db"])
    with closing(sqlite3.connect("file:/backup/jobs.db?mode=ro&immutable=1", uri=True)) as db, jobs.connect() as pg:
        if isinstance(pg, sqlite3.Connection) or root != Path("/var/lib/afq"):
            raise ValueError("Use a new Docker PostgreSQL workspace")
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Inconsistent backup")
        if db.execute("SELECT 1 FROM jobs WHERE state IN ('queued','running')").fetchone():
            raise ValueError("Active tasks")
        if any(root.iterdir()):
            raise ValueError("Target research volume must be empty")
        tables = {r["tablename"] for r in pg.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")}
        for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
            if name not in tables:
                raise ValueError(f"Unknown table {name}")
            table = sql.Identifier(name)
            if name == "paper_stop":
                old = db.execute("SELECT id,version,frozen,reason FROM paper_stop").fetchall()
                if len(old)!=1 or old[0][0]!=1 or old[0][1]<0 or old[0][2] not in (0,1):
                    raise ValueError("Invalid source emergency-stop state")
                updated=pg.execute("UPDATE paper_stop SET version=%s,frozen=%s,reason=%s WHERE id=1 AND version=0 AND frozen=0 AND reason=''",old[0][1:])
                if updated.rowcount!=1:
                    raise ValueError("Target emergency-stop state is not pristine")
                continue
            if pg.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(table)).fetchone():
                raise ValueError(f"Nonempty target table {name}")
            records = db.execute('SELECT * FROM "' + name.replace('"', '""') + '"')
            columns = sql.SQL(",").join(sql.Identifier(c[0]) for c in records.description)
            count = 0
            with pg.cursor().copy(sql.SQL("COPY {} ({}) FROM STDIN").format(table, columns)) as copy:
                for row in records:
                    # Preserve trial parameter digests and signed evidence byte-for-byte.
                    copy.write_row(row)
                    count += 1
            if pg.execute(sql.SQL("SELECT count(*) AS n FROM {}").format(table)).fetchone()["n"] != count:
                raise ValueError(f"Row count mismatch {name}")
            print(name, count)
        for rel, expected in files.items():
            if rel == "jobs.db":
                continue
            src, dst = source / rel, root / rel
            if not src.resolve().is_relative_to(source) or not dst.resolve().is_relative_to(root):
                raise ValueError("Invalid path")
            dst.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(src, dst)
            check(dst, expected)
        print("Verified research files", len(files) - 1)


if __name__ == "__main__":
    migrate()
