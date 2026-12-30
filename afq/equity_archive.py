"""Read-only US daily history. This store is never a training, price or order feed."""

from __future__ import annotations

import csv
from datetime import date
from functools import lru_cache
import io
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq

from .data import digest, load, save, utc


def checked(path, sha):
    if not re.fullmatch(r"[a-f0-9]{64}", sha) or path.is_symlink():
        raise ValueError("归档文件标识无效")
    raw = path.read_bytes()
    if digest(raw) != sha:
        raise ValueError("归档摘要不符")
    return raw


def block(base, sha):
    if not re.fullmatch(r"[a-f0-9]{64}", sha):
        raise ValueError("分区标识无效")
    path = base / sha[:2] / sha
    if path.parent.is_symlink():
        raise ValueError("分区路径无效")
    return path


FIELDS = ("date", "open", "high", "low", "close", "volume", "adj_close",
          "vendor", "adjustment_type")


def import_catalog(root, blocks, catalog, *, snapshot, directory_sha, catalog_sha):
    """Offline, create-only migration of a reviewed equities release, never the legacy DB."""
    if not re.fullmatch("[a-f0-9]{20}", snapshot):
        raise ValueError("无效版本")
    target = root / "browse-us"
    if target.exists():
        raise FileExistsError("历史浏览库已存在，禁止覆盖")
    directory = json.loads(checked(block(blocks, directory_sha), directory_sha))
    csv_text = checked(catalog, catalog_sha).decode("utf-8-sig")
    index = {}
    with TemporaryDirectory(dir=root) as tmp:
        out = Path(tmp) / "release"
        out.mkdir()
        for row in csv.DictReader(io.StringIO(csv_text)):
            code = row["证券代码"]
            if not code or code in index or row["快照"] != snapshot:
                raise ValueError("代码重复或版本不符")
            item = directory[code]
            parts = item["parts"]
            n = int(row["入库日线"])
            full = int(row["完整量价行"])
            gaps = int(row["待核实交易日数"])
            if not (
                parts and row["行情起点"] == parts[0]["first"]
                and row["行情终点"] == parts[-1]["last"]
                and n == sum(p["rows"] for p in parts)
                and 0 <= full == item["info"]["complete_bars"] <= n
                and 0 <= gaps == item["info"]["gap_count"]
            ):
                raise ValueError(f"{code} 覆盖统计不符")
            previous = None
            for p in parts:
                sha = p["sha256"]
                raw = checked(block(blocks, sha), sha)
                table = pq.ParquetFile(pa.BufferReader(raw))
                days = table.read(columns=["date"])["date"].to_numpy()
                if not (
                    len(raw) == p["bytes"] and len(days) == p["rows"] > 0
                    and set(FIELDS) <= set(table.schema_arrow.names)
                    and str(days[0])[:10] == p["first"] and str(days[-1])[:10] == p["last"]
                    and (days[1:] > days[:-1]).all()
                    and (previous is None or p["first"] > previous)
                ):
                    raise ValueError(f"{code} 分区结构或交易日不符")
                previous = p["last"]
                dest = block(out, sha)
                dest.parent.mkdir(exist_ok=True)
                if not dest.exists():
                    dest.write_bytes(raw)
                    checked(dest, sha)
            index[code] = dict(
                code=code, name=row["名称"], exchange=row["交易所"], kind=row["证券类别"],
                first=parts[0]["first"], last=parts[-1]["last"], rows=n, full=full, gaps=gaps,
                delisted=row["退市标签"] == "1", listed=row["已核实上市日"] or None,
                conflict=row["日期冲突"] == "1", parts=parts,
            )
        if not index or index.keys() != directory.keys():
            raise ValueError("证券目录不完整")
        summary = dict(
            snapshot=snapshot, imported=utc(), instruments=len(index),
            first=min(x["first"] for x in index.values()), last=max(x["last"] for x in index.values()),
            rows=sum(x["rows"] for x in index.values()), full=sum(x["full"] for x in index.values()),
            gaps=sum(x["gaps"] for x in index.values()),
            partitions=sum(len(x["parts"]) for x in index.values()),
            training_eligible=False, historical_evidence=False,
        )
        raw = json.dumps(dict(summary=summary, securities=index), ensure_ascii=False,
                         separators=(",", ":"), allow_nan=False).encode()
        (out / "index.json").write_bytes(raw)
        save(out / "receipt.json", dict(sha256=digest(raw), directory_sha=directory_sha,
                                         catalog_sha=catalog_sha, snapshot=snapshot))
        checked(out / "index.json", digest(raw))
        out.rename(target)
    return summary


@lru_cache(maxsize=1)
def _parse(raw):
    return json.loads(raw)


def inventory(root):
    base = root / "browse-us"
    if not base.exists():
        return None
    if base.is_symlink():
        raise ValueError("无效的历史库路径")
    receipt = load(base / "receipt.json")
    result = _parse(checked(base / "index.json", receipt["sha256"]))
    if result["summary"]["snapshot"] != receipt["snapshot"]:
        raise ValueError("浏览版本不一致")
    return result


def sample_page(root, series, page):
    """Small archived samples are kept separate even for matching US tickers."""
    base = root / "browse-samples"
    if not base.exists():
        return dict(series=[], items=[])
    if base.is_symlink():
        raise ValueError("样本库路径无效")
    receipt = load(base / "receipt.json")
    doc = json.loads(checked(base / "series.json", receipt["sha256"]))
    if receipt["version"] != doc["version"]:
        raise ValueError("样本版本不符")
    groups = doc["series"]
    if not 0 <= series < len(groups):
        return None
    return dict(
        series=[{k: v for k, v in s.items() if k != "bars"} for s in groups],
        items=groups[series]["bars"][page*50:(page+1)*50],
    )


def search(root, query, page, size, delisted=False):
    doc = inventory(root)
    if not doc:
        return dict(summary=None, items=[], total=0)
    q = query.strip().casefold()
    matches = [
        s for s in doc["securities"].values()
        if (not delisted or s["delisted"]) and (q in s["code"].casefold() or q in s["name"].casefold())
    ]
    matches.sort(key=lambda s: (s["code"].casefold() != q, not s["code"].casefold().startswith(q), s["code"]))
    items = [{k: v for k, v in s.items() if k != "parts"} for s in matches[page*size:(page+1)*size]]
    return dict(summary=doc["summary"], total=len(matches), items=items)


def bars(root, snapshot, symbol, end: date | None, start: date | None = None):
    doc = inventory(root)
    if not doc or doc["summary"]["snapshot"] != snapshot:
        raise ValueError("浏览版本已变化")
    item = doc["securities"].get(symbol)
    if not item:
        return None
    before = end.isoformat() if end else item["last"]
    after = start.isoformat() if start else item["first"]
    result = []
    for part in reversed(item["parts"]):
        if part["last"] < after:
            break
        if part["first"] > before:
            continue
        sha = part["sha256"]
        raw = checked(block(root / "browse-us", sha), sha)
        table = pq.ParquetFile(pa.BufferReader(raw))
        # Only partitions with reviewed repairs have a secondary vendor column.
        columns = list(FIELDS)
        if "repair_vendor" in table.schema_arrow.names:
            columns.append("repair_vendor")
        frame = table.read(columns=columns).to_pandas()
        days = frame.date.dt.strftime("%Y-%m-%d")
        selected = frame[days.between(after, before)].tail(51 - len(result)).iloc[::-1]
        result.extend(json.loads(selected.to_json(orient="records", date_format="iso", double_precision=15)))
        if len(result) == 51:
            break
    return dict(items=result[:50], earlier=result[50]["date"][:10] if len(result)>50 else None)
