"""Verify the local research lake and export only coverage and provenance, never credentials."""

from __future__ import annotations

import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from tempfile import NamedTemporaryFile
import os

import pandas as pd
from . import jobs, lake, center_quality
from .data import utc
from .history import checksum


def export(root: Path):
    base = root / "center"
    with jobs.connect() as db:
        archive = lake.latest(db, "archive")
        directory = lake.latest(db, "directory")
        if not archive or not directory:
            raise ValueError("缺少历史归档或名录")
        checks = center_quality.checks(db)
        streams = [
            json.loads(x["manifest"])
            for x in jobs.sql(
                db,
                """select manifest from center_parts where stream in ('archive','directory','SPX','VIX','treasury','halts','fed')
              or provider in ('sec','fred') order by stream,revision""",
            ).fetchall()
        ]
    src, receipt = lake.archive_source(root)
    if (
        receipt["archive"] != archive["archive"]
        or receipt["source_files"] != archive["source_files"]
    ):
        raise ValueError("归档已变更，等待重建")
    for m in streams:
        for key in m["files"]:
            lake.partfile(base, m, key, True)
        if (
            m["stream"] != "archive"
            and checksum(base / "receipts" / m["sha"]) != m["sha"]
        ):
            raise ValueError("原始文件已改变")
    coverage = pd.read_parquet(lake.partfile(base, archive, "coverage"))
    gaps = pd.read_parquet(lake.partfile(base, archive, "gaps"))
    names = pd.read_parquet(lake.partfile(base, directory))
    missing = (
        gaps.groupby("ticker").missing.sum().reindex(coverage.ticker, fill_value=0)
    )
    if not (
        missing.to_numpy() == (coverage.expected - coverage.complete_days).to_numpy()
    ).all():
        raise ValueError("逐代码缺口与日线覆盖不一致")
    focus = coverage[coverage.ticker.isin(["GE", "DHR", "BWA", "CTVA", "WBD"])]
    summary = dict(
        created=utc(),
        archive=archive,
        directory=directory,
        checks=checks,
        directory_without_matching_ticker=int(
            (~names.symbol.isin(coverage.ticker)).sum()
        ),
        scope="Ticker overlap only. No identity link or assertion of investability.",
        priority=json.loads(focus.to_json(orient="records", date_format="iso")),
        versions=len(streams),
    )
    dest = base / "audits"
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / (archive["id"] + "-" + directory["id"] + ".zip")
    with NamedTemporaryFile(dir=dest, delete=False) as temp:
        with ZipFile(temp, "w", compression=ZIP_DEFLATED) as z:
            for name, obj in [("summary", summary), ("versions", streams)]:
                z.writestr(
                    name + ".json",
                    json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False),
                )
            for name, frame in [("coverage", coverage), ("gaps", gaps)]:
                z.writestr(name + ".csv", frame.to_csv(index=False).encode("utf-8-sig"))
    os.replace(temp.name, target)
    return target


if __name__ == "__main__":
    print(export(jobs.data_root()))
