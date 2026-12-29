"""Reconcile a sealed daily strategy study offline, without database access.

Run python scripts/verify_strategy.py PATH_TO_STUDY_DIR SHA256_FROM_EVIDENCE
Use the digest recorded independently in strategy_evidence or the exported report.
"""

import argparse
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path
import re


def verify(folder, seal):
    def check(ok, what):
        if not ok:
            raise ValueError(what)

    def load(key, compressed=False):
        check(re.fullmatch("[0-9a-f]{64}", key), "invalid digest")
        data = (folder / (key + (".json.gz" if compressed else ".json"))).read_bytes()
        check(hashlib.sha256(data).hexdigest() == key, "digest mismatch: " + key)
        return json.loads(gzip.decompress(data) if compressed else data)

    report = load(seal)
    windows = report["windows"]
    check(
        windows["search"][-1]
        < windows["validation"][0]
        < windows["validation"][-1]
        < windows["shadow"][0],
        "overlapping decision dates",
    )
    cards = {m["id"]: m for m in report["models"]}
    candidates = [x for x in report["search"] if x["generation"]]
    ids = {x["id"] for x in candidates}
    check(len(ids) == len(candidates) == report["generated"], "duplicate rule")
    check(
        max(candidates, key=lambda c: c["score"])["id"] == report["selected"],
        "selection",
    )
    check(
        not ids.intersection(
            (report["config"].get("lineage") or {}).get("exclude", [])
        ),
        "reused rule",
    )
    totals = Counter()
    for name, book in report["results"].items():
        for phase in ("validation", "shadow"):
            history = load(book["traces"][phase], True)
            check([d["day"] for d in history] == windows[phase], "calendar")
            check([d["nav"] for d in history] == book[phase]["nav"], "unmatched NAV")
            trades = 0
            last = ""
            for day in history:
                date = day["day"]
                tag = f"{name}/{phase}/{date}"
                card = cards[day["model"]]
                check(
                    card["mature"]
                    < card["decisions"][0]
                    <= date
                    <= card["decisions"][1],
                    tag,
                )
                check(day["rule"] == book["id"] and date > last, tag)
                check(day["cash"] >= day["unsettled"] >= 0, tag)
                positions = sum(x["held"] * x["reference"] for x in day["rows"])
                check(day["cash"] + day["receivable"] + positions == day["nav"], tag)
                totals["account_days"] += 1
                for row in day["rows"]:
                    parts = day["sleeves"].get(row["symbol"], {})
                    check(sum(x["shares"] for x in parts.values()) == row["held"], tag)
                    check(row["target"] == row["held"] + row["quantity"] >= 0, tag)
                    totals["decisions"] += 1
                seen = set()
                for event in day["fills"]:
                    check(
                        last and event["decision"] == last and event["day"] == date, tag
                    )
                    check(event["symbol"] not in seen, tag)
                    seen.add(event["symbol"])
                    totals["orders"] += 1
                    if "quantity" not in event:
                        totals["rejected"] += 1
                        continue
                    parts = event["allocations"]
                    check(
                        sum(x["shares"] for x in parts.values()) == event["quantity"],
                        tag,
                    )
                    check(
                        sum(x["fee"] for x in parts.values()) == event["fee_cents"], tag
                    )
                    totals["multi_allocations"] += int(len(parts) > 1)
                    totals["fills"] += 1
                    trades += 1
                last = date
            m = book[phase]["metrics"]
            check(trades == m["trades"], "trade count")
            value = (
                report["capital"] / 100
                + m["realized"]
                + m["unrealized"]
                + m["dividend_usd"]
            )
            check(abs(value - m["final_usd"]) < 0.005, "P&L")
    return dict(totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("seal")
    args = parser.parse_args()
    print(json.dumps(verify(args.folder, args.seal), indent=2))
