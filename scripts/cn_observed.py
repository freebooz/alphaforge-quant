"""Import source-dated stock lists as observations, not effective-date changes."""

from datetime import date
import re
import csv
import json
import requests
import cn_open as base


def collect():
    repo = "OkHuang/Daily-Stocks"
    with (base.root / "observed.csv").open("w", encoding="utf8", newline="") as stream:
        for slug, code, size in [
            ("sse50", "000016", 50),
            ("csi300", "000300", 300),
            ("csi500", "000905", 500),
            ("csi1000", "000852", 1000),
        ]:
            response = requests.get(
                f"https://raw.githubusercontent.com/{repo}/main/stock_code/{slug}.txt",
                timeout=20,
            )
            response.raise_for_status()
            data = response.content.decode("utf8")
            stamp = date.fromisoformat(
                re.search(r"更新时间: (\d{4}-\d{2}-\d{2})", data)[1]
            ).isoformat()
            symbols = re.findall(r"^([0-9]{6})\.(?:SH|SZ|BJ)\s*$", data, re.M)
            if len(symbols) != size or len(set(symbols)) != size or stamp > base.latest:
                raise ValueError(code)
            csv.writer(stream).writerows(
                ("index", s, stamp, code, json.dumps(dict(observed=stamp)), repo)
                for s in symbols
            )
    base.send("observed.csv", base.REF_LOAD, base.sha(base.root / "observed.csv"))


if __name__ == "__main__":
    base.calendar()
    collect()
