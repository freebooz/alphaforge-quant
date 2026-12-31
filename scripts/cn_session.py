"""Collect dated research observations for the three CN venues."""

from datetime import datetime
import json, re, time, math, concurrent.futures as cf
import pandas as pd
import requests
import cn_open as base

root = base.root / "session"
root.mkdir(exist_ok=True)
headers = {"Referer": "https://finance.sina.com.cn/"}


def fetch(url, params):
    for i in range(3):
        try:
            time.sleep(0.4)
            r = requests.get(url, params=params, headers=headers, timeout=(5, 12))
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError):
            if i == 2:
                raise
            time.sleep(2)


def listing():
    codes = set()
    for i in range(1, 100):
        data = fetch(
            "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData",
            dict(
                page=i,
                num=80,
                sort="symbol",
                asc=1,
                node="hs_a",
                symbol="",
                _s_r_a="page",
            ),
        )
        if not data:
            break
        for item in data:
            code = item["symbol"]
            if re.fullmatch(
                r"sh(?:60[0135]|688)\d{3}|sz(?:00[0123]|30[012])\d{3}|bj920\d{3}", code
            ):
                codes.add(code)
        if len(data) < 80:
            break
    if len(codes) < 5400:
        raise ValueError(len(codes))
    (root / "symbols.json").write_text(json.dumps(sorted(codes)))
    return sorted(codes)


def close(codes):
    today = pd.Timestamp.now(tz="Asia/Shanghai")
    if today.hour < 15 or str(today.date()) != base.latest:
        raise ValueError("Not a completed session")
    results = []
    for n in range(0, len(codes), 65):
        group = codes[n : n + 65]
        for attempt in range(3):
            time.sleep(0.45)
            try:
                r = requests.get(
                    "https://hq.sinajs.cn/list=" + ",".join(group),
                    headers=headers,
                    timeout=12,
                )
                r.raise_for_status()
                records = re.findall(
                    r'hq_str_([a-z]{2}\d{6})="([^"]*)"', r.content.decode("gb18030")
                )
                if len(records) == len(group):
                    break
            except requests.RequestException:
                if attempt == 2:
                    raise
        else:
            raise ValueError("incomplete quote batch")
        for code, line in records:
            v = line.split(",")
            if (
                len(v) < 32
                or code not in group
                or v[30] != base.latest
                or v[31] < "15:00:00"
            ):
                continue
            op, prev, c, h, l, bid, ask, vol, amount = map(float, v[1:10])
            if not (
                0 < l <= min(op, c) <= max(op, c) <= h
                and vol > 0
                and amount > 0
                and math.isfinite(h + vol + amount)
            ):
                continue
            results.append(
                dict(
                    day=base.latest,
                    symbol=code[2:],
                    venue=code[:2],
                    open=op,
                    high=h,
                    low=l,
                    close=c,
                    previous=prev,
                    volume=vol,
                    turnover=amount,
                )
            )
    df = pd.DataFrame(results)
    if len(df) < 5300 or df.symbol.duplicated().any() or len(df.venue.unique()) != 3:
        raise ValueError(len(df))
    print(df.groupby("venue").size(), flush=True)
    df.to_parquet(root / "close.parquet", index=False)


def bars(code):
    path = root / (code + ".json")
    if (
        path.exists()
        and path.stat().st_size > 10
        and datetime.fromtimestamp(path.stat().st_mtime).date().isoformat()
        == base.latest
    ):
        return
    data = fetch(
        "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData",
        dict(symbol=code, scale=240, ma="no", datalen=90),
    )
    if data:
        path.write_text(json.dumps(data))


def history(codes):
    with cf.ThreadPoolExecutor(4) as pool:
        for i, f in enumerate([pool.submit(bars, c) for c in codes]):
            if i % 500 == 0:
                print(i, flush=True)
            try:
                f.result()
            except requests.RequestException as e:
                print(type(e).__name__, flush=True)


if __name__ == "__main__":
    base.calendar()
    stocks = listing()
    print("listed", len(stocks), flush=True)
    close(stocks)
    history(stocks)
