"""Content-addressed HTTP receipts. Only fixed provider routes, never persist secrets."""

import os
import time
import re
from uuid import uuid4
from email.utils import parsedate_to_datetime

import requests
from contextvars import ContextVar
from contextlib import contextmanager
from .data import save, load, utc, digest
from .history import checksum


# Task-local counters only. Never store a URL, header, payload or exception text.
_http_events = ContextVar("afq_collector_http", default=None)


@contextmanager
def measure_requests():
    samples = []
    token = _http_events.set(samples)
    try:
        yield samples
    finally:
        _http_events.reset(token)


def _request(*args, **kwargs):
    start = time.monotonic()
    state = "error"
    try:
        response = requests.get(*args, **kwargs)
        code = response.status_code
        state = "ok" if code in (200, 206, 304) else str(code)
        return response
    except requests.Timeout:
        state = "timeout"
        raise
    finally:
        events = _http_events.get()
        if events is not None:
            events.append((state, round((time.monotonic()-start)*1000)))


class Wait(Exception):
    def __init__(self, status, seconds):
        self.status = status
        self.seconds = seconds
        super().__init__(str(status))


def receipt(root, key, url, headers=None, params=None, *, large=False):
    folder = root / "receipts"
    folder.mkdir(parents=True, exist_ok=True)
    token = digest(key.encode())
    info = folder / (token + ".json")
    old = load(info) if info.exists() else {}
    h = {"User-Agent": "AlphaForge Quant/3.0 research collector"}
    if large:
        h["Accept-Encoding"] = "identity"
    if url.startswith("https://www.sec.gov/") and os.getenv("AFQ_SEC_CONTACT"):
        h["User-Agent"] += " " + os.environ["AFQ_SEC_CONTACT"]
    h.update(headers or {})
    if old.get("etag") and (folder / old["sha"]).is_file():
        h["If-None-Match"] = old["etag"]
    partial = folder / (token + ".partial") if large else folder / uuid4().hex
    state = folder / (token + ".resume")
    offset = 0
    if large and state.exists() and partial.exists():
        offset = partial.stat().st_size
        h.update({"Range": f"bytes={offset}-", "If-Range": state.read_text()})
    with _request(
        url,
        headers=h,
        params=params,
        timeout=(6, 40),
        stream=True,
        allow_redirects=False,
    ) as res:
        if res.status_code == 304 and old:
            if checksum(folder / old["sha"]) != old["sha"]:
                info.unlink()
                raise ValueError("历史摘要异常")
            return folder / old["sha"], dict(old, downloaded=0)
        if res.status_code not in (200, 206):
            raw = res.headers.get("Retry-After", "60")
            try:
                delay = max(1, int(raw))
            except ValueError:
                try:
                    delay = max(
                        1, int(parsedate_to_datetime(raw).timestamp() - time.time())
                    )
                except Exception:
                    delay = 60
            if res.status_code in (412, 416) and state.exists():
                state.unlink()
            raise Wait(res.status_code, delay)
        etag = res.headers.get("ETag", "")
        identity = res.headers.get("Content-Encoding", "identity") == "identity"
        if res.status_code == 206:
            m = re.fullmatch(
                r"bytes (\d+)-(\d+)/(\d+)", res.headers.get("Content-Range", "")
            )
            if (
                not m
                or not offset
                or int(m[1]) != offset
                or int(m[2]) + 1 != int(m[3])
                or etag != h["If-Range"]
                or not identity
            ):
                if state.exists():
                    state.unlink()
                raise ValueError("无效续传")
        else:
            offset = 0
        total = 0
        if large and state.exists() and not offset:
            state.unlink()
        limit = (1024 if large else 64) * 1024**2
        try:
            with partial.open("ab" if offset else "wb") as f:
                if large and identity and etag and not etag.startswith("W/"):
                    state.write_text(etag)
                for chunk in res.iter_content(262144):
                    total += len(chunk)
                    if total + offset > limit:
                        raise ValueError("超出单包预算")
                    f.write(chunk)
                    if large:
                        time.sleep(0.015)
            if not total or (
                identity and int(res.headers.get("Content-Length", total)) != total
            ):
                raise ValueError("下载不完整")
            if offset and partial.stat().st_size != int(m[3]):
                raise ValueError("续传长度不符")
            sha = checksum(partial)
            dest = folder / sha
            if dest.exists() and checksum(dest) == sha:
                partial.unlink()
            else:
                partial.replace(dest)
            if state.exists():
                state.unlink()
            rec = dict(
                sha=sha,
                received=utc(),
                bytes=dest.stat().st_size,
                etag=etag if not params else "",
                modified=res.headers.get("Last-Modified"),
                downloaded=total,
            )
            if old.get("sha") == sha:
                rec["received"] = old["received"]
            save(info, rec)
            return dest, rec
        finally:
            if not large and partial.exists():
                partial.unlink(missing_ok=True)
