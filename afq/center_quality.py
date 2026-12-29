"""Checks compare only common observations. No automatic averaging or splicing."""

from functools import lru_cache
import pandas as pd
from . import lake, jobs
from .history import checksum
from .data import load


def compare(left, right, tolerance):
    both = (
        pd.concat([left.rename("a"), right.rename("b")], axis=1, join="inner")
        .dropna()
        .sort_index()
    )
    if both.index.has_duplicates:
        raise ValueError("重复日期")
    delta = (both.a - both.b).abs()
    bad = both.loc[delta > tolerance + 1e-10]
    return dict(
        compared=len(both),
        conflicts=len(bad),
        tolerance=tolerance,
        first=str(both.index.min())[:10] if len(both) else None,
        last=str(both.index.max())[:10] if len(both) else None,
        examples=[
            dict(day=str(k)[:10], left=float(v.a), right=float(v.b))
            for k, v in bad.tail(10).iterrows()
        ],
    )


def checks(db):
    manifests = [lake.latest(db, s) for s in ("SPX", "archive", "DGS10", "treasury")]
    import json

    return _checks(jobs.ROOT, json.dumps(manifests, sort_keys=True))


@lru_cache(maxsize=3)
def _checks(root, signature):
    import json

    spx, archive, dgs, treasury = json.loads(signature)
    out = []

    def read(m):
        df = pd.read_parquet(lake.partfile(root / "center", m, verify=True))
        return df.set_index(pd.to_datetime(df.date))

    if dgs and treasury:
        rates = read(treasury)
        out.append(
            dict(
                pair="FRED DGS10 / Treasury 10 Yr",
                unit="百分点 · 同源渠道",
                versions=[dgs["id"], treasury["id"]],
                **compare(
                    read(dgs).value,
                    rates.loc[rates.maturity == "10 Yr", "value"],
                    0.001,
                ),
            )
        )
    if spx and archive:
        info = load(root / "history/latest.json")
        if info["snapshot"] == archive["archive"]:
            path = root / "raw/history" / archive["raw_cache"] / "daily_prices.parquet"
            expected = info["sources"][path.name]["sha256"]
            if checksum(path) != expected:
                raise ValueError("指数摘要不符")
            other = pd.read_parquet(path, columns=["^GSPC"])["^GSPC"]
            out.append(
                dict(
                    pair="Cboe SPX / HerdingAI ^GSPC",
                    unit="指数点",
                    versions=[spx["id"], expected],
                    **compare(read(spx).close, other, 0.05),
                )
            )
    return out


def price_checks(db, key, df):
    # The same ticker is only a reconciliation candidate. Different feed volume is incomparable.
    from .vendors import KEYS

    parts = key.split("/")
    out = []
    for provider in ("alpaca", "massive", "twelve"):
        if provider == parts[1] or provider not in KEYS:
            continue
        m = lake.latest(db, "/".join([parts[0], provider, *parts[2:]]))
        if not m or not m["rows"]:
            continue
        other = pd.read_parquet(lake.partfile(jobs.ROOT / "center", m, verify=True))
        item = dict(
            other=m["id"],
            provider=provider,
            volume="different_scope",
            **compare(df.set_index("date").close, other.set_index("date").close, 0.01),
        )
        if df.feed.iloc[0] == other.feed.iloc[0]:
            item["volume"] = compare(
                df.set_index("date").volume, other.set_index("date").volume, 0
            )
        out.append(item)
    return out
