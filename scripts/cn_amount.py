"""Recover missing historical amount (CNY) from public daily reports."""

from concurrent.futures import ThreadPoolExecutor
import json, time
import pandas as pd
import requests
import cn_open as base

folder = base.root / "amount-days"


def download(batch):
    codes, start, end = batch
    path = folder / f"{start}-{end}-{codes[0]}-{codes[-1]}.parquet"
    if path.exists():
        return
    for attempt in range(3):
        try:
            time.sleep(0.55 + attempt)
            res = requests.get(
                "https://q.stock.sohu.com/hisHq",
                params=dict(
                    code=",".join("cn_" + c for c in codes),
                    start=start,
                    end=end,
                    stat=0,
                    order="D",
                    period="d",
                    rt="json",
                ),
                timeout=22,
            )
            res.raise_for_status()
            payload = res.json()
            if not isinstance(payload, list):
                raise ValueError("no daily quotes")
            rows = []
            for item in payload:
                s = item.get("code", "")[3:]
                if s not in codes or item.get("status") != 0:
                    continue
                for q in item.get("hq", []):
                    day = q[0]
                    if not start <= day.replace("-", "") <= end:
                        continue
                    if q[8] in ["-", "--", None]:
                        continue
                    rows.append((s, day, float(q[2]), float(q[7]), float(q[8]) * 10000))
            frame = pd.DataFrame(rows, columns="symbol day close lots amount".split())
            if frame.empty or frame.duplicated(["day", "symbol"]).any():
                raise ValueError(codes[0])
            frame.to_parquet(path.with_suffix(".tmp"), index=False)
            path.with_suffix(".tmp").replace(path)
            return
        except (requests.RequestException, ValueError, KeyError, IndexError) as exc:
            if attempt == 2:
                print("retry needed", codes[0], str(exc)[:80], flush=True)


def refresh():
    folder.mkdir(exist_ok=True)
    days = base.calendar().stamp.astype(str)
    codes = [
        s[2:] for s in json.loads((base.root / "session" / "symbols.json").read_text())
    ]
    start = "20260801" if not (folder / "initialized").exists() else days.iloc[-6]
    batches = [
        (codes[i : i + 24], start, days.iloc[-1]) for i in range(0, len(codes), 24)
    ]
    with ThreadPoolExecutor(2) as pool:
        for n, _ in enumerate(pool.map(download, batches)):
            if n % 40 == 0:
                print("amount batches", n, len(batches), flush=True)
    if not all(
        (folder / f"{a}-{b}-{c[0]}-{c[-1]}.parquet").exists() for c, a, b in batches
    ):
        raise ValueError("incomplete daily amount batches")
    (folder / "initialized").touch()


if __name__ == "__main__":
    refresh()
