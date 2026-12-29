"""Check local evidence with a separately supplied SHA-256. No uploads or remote URLs."""

from __future__ import annotations

from pathlib import Path
from .data import digest


def label(s):
    if (
        not isinstance(s, str)
        or not 1 <= len(s) <= 100
        or s != s.strip()
        or not s.isprintable()
    ):
        raise ValueError("凭据标识为空或格式错误")
    return s


def reviewed(row):
    if label(row["reviewer"]).casefold() == label(row["prepared_by"]).casefold():
        raise ValueError("须由另一人复核")
    if row["approved"] is not True:
        raise ValueError("缺少复核确认")


def local(base: Path, name: str):
    path = Path(name)
    if path.drive or path.root or ".." in path.parts:
        raise ValueError("须使用凭据包内相对路径")
    result = (base / path).resolve(strict=True)
    if not result.is_relative_to(base.resolve()) or result == base.resolve():
        raise ValueError("凭据路径越界")
    return result


def proof(base, item):
    path = local(base, item["file"])
    if not path.is_file() or not 0 < path.stat().st_size <= 32 * 1024**2:
        raise ValueError("凭据文件为空或超限")
    sha = digest(path.read_bytes())
    if sha != item["sha256"]:
        raise ValueError("凭据摘要不匹配")
    return sha
