"""Back up idle SQLite workspaces. Never restore in place."""

import argparse
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import shutil
import sqlite3
import subprocess
import os
import sys

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "afq-data"
FILES = (
    "snapshots",
    "imports",
    "runs",
    "raw/history",
    "research-inputs",
    "history",
    "audits",
    "quarantine",
    "raw/local",
    "daily",
    "inbox",
    "market-data",
    "dynamic",
    "dynamic-us-v3",
    "checkpoints",
    "challengers",
)


def signature(file):
    with file.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify(directory):
    manifest = json.loads((directory / "backup.json").read_bytes())
    for name, expected in manifest["files"].items():
        resolved = (directory / name).resolve()
        if (
            not resolved.is_relative_to(directory.resolve())
            or signature(resolved) != expected
        ):
            raise ValueError(f"文件校验失败 {name}")
    if "jobs.db" not in manifest["files"]:
        raise ValueError("备份清单缺少数据库")
    db = sqlite3.connect((directory / "jobs.db").as_uri() + "?mode=ro", uri=True)
    try:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("数据库不一致")
        runs = db.execute("SELECT run_id FROM jobs WHERE state='done'").fetchall()
    finally:
        db.close()
    env = dict(os.environ, AFQ_DATA_DIR=str(directory), AFQ_MODE="paper")
    env.pop("AFQ_DB_HOST", None)
    for (rid,) in runs:
        subprocess.run(
            [sys.executable, "-m", "afq", "verify", "--run", rid],
            cwd=ROOT,
            env=env,
            check=True,
        )
    if signature(directory / "jobs.db") != manifest["files"]["jobs.db"]:
        raise ValueError("验证期间备份数据库被修改")
    return len(runs)


def backup(target):
    target.mkdir(parents=True, exist_ok=False)
    src = sqlite3.connect((DATA / "jobs.db").as_uri() + "?mode=ro", uri=True)
    dst = sqlite3.connect(target / "jobs.db")
    try:
        src.backup(dst)
        if dst.execute(
            "SELECT COUNT(*) FROM jobs WHERE state IN ('running','queued')"
        ).fetchone()[0]:
            raise ValueError("请等待当前任务完成后再备份")
    finally:
        src.close()
        dst.close()
    for rel in FILES:
        if (DATA / rel).is_dir():
            shutil.copytree(
                DATA / rel,
                target / rel,
                ignore=shutil.ignore_patterns("parts", "*.partial"),
            )
    for path in (DATA / "raw").glob("?" * 40):
        if path.is_dir():
            shutil.copytree(path, target / "raw" / path.name)
    files = {
        p.relative_to(target).as_posix(): signature(p)
        for p in target.rglob("*")
        if p.is_file()
    }
    (target / "backup.json").write_text(
        json.dumps({"files": files}, sort_keys=True, indent=2), encoding="utf8"
    )
    return verify(target)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("op", choices=["backup", "restore", "verify"])
    p.add_argument("source", nargs="?", type=Path)
    args = p.parse_args()
    suffix = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    if args.op == "backup":
        if args.source is not None:
            DATA = args.source.resolve()
        directory = ROOT / ".dev" / "backups" / suffix
        if directory.is_relative_to(DATA) or not (DATA / "jobs.db").is_file():
            p.error("需要包含 jobs.db 且独立于备份目标的 SQLite 工作区")
        count = backup(directory)
    else:
        if args.source is None:
            p.error("需要备份目录")
        directory = args.source.resolve()
        count = verify(directory)
        if args.op == "restore":
            target = ROOT / ".dev" / "restores" / suffix
            if target.is_relative_to(directory):
                raise ValueError("禁止恢复到备份目录内")
            shutil.copytree(directory, target)
            count = verify(target)
            directory = target
    print("OK", args.op, directory, "runs", count)
