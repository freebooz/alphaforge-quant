"""Checks compare only common observations. No automatic averaging or splicing."""

from .rooms import cached as lru_cache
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

    return _checks(jobs.data_root(), json.dumps(manifests, sort_keys=True))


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


def price_checks(db, key, df, manifest=None):
    # Ticker matches identify candidates, never independent corroboration.
    import json
    from .vendors import KEYS

    parts = key.split("/")
    if len(parts) < 4:
        return []
    source = manifest or {}
    out = []
    for provider in ("alpaca", "massive", "twelve"):
        if provider not in KEYS:
            continue
        prefix = f"bars/{provider}/{df.symbol.iloc[0]}/1Day/"
        rows = jobs.sql(
            db,
            """SELECT p.manifest FROM center_parts p JOIN
            (SELECT stream,max(revision) AS r FROM center_parts WHERE stream>=? AND stream<? AND stream<>?
             GROUP BY stream) x ON x.stream=p.stream AND x.r=p.revision WHERE p.rows_n>0""",
            (prefix, prefix[:-1] + "0", key),
        ).fetchall()
        for row in rows:
            m = json.loads(row["manifest"])
            if (
                m.get("first", "")[:10] > str(df.date.max())
                or m.get("last", "9999")[:10] < str(df.date.min())
                or m.get("symbol") != df.symbol.iloc[0]
            ):
                continue
            same = provider == parts[1]
            equivalent = all(
                source.get(k) and source[k] == m.get(k)
                for k in ("feed", "currency", "basis", "session")
            )
            identity = bool(
                source.get("security_id")
                and source["security_id"] == m.get("security_id")
            )
            if not equivalent or not (same or identity):
                out.append(
                    dict(
                        other=m["id"],
                        provider=provider,
                        compared=0,
                        conflicts=0,
                        comparable=False,
                        reason="identity_or_scope_unconfirmed",
                    )
                )
                continue
            other = pd.read_parquet(lake.partfile(jobs.data_root() / "center", m, verify=True))
            left, right = df.set_index("date"), other.set_index("date")
            common = left.index.intersection(right.index)
            delta = (
                left.loc[common, ["open", "high", "low", "close", "volume"]]
                - right.loc[common, ["open", "high", "low", "close", "volume"]]
            ).abs()
            bad = delta.gt(
                [0, 0, 0, 0, 0] if same else [0.01, 0.01, 0.01, 0.01, 0]
            ).any(axis=1)
            independent = (
                not same
                and identity
                and bool(
                    source.get("upstream")
                    and m.get("upstream")
                    and source["upstream"] != m["upstream"]
                )
            )
            out.append(
                dict(
                    other=m["id"],
                    provider=provider,
                    compared=len(common),
                    conflicts=int(bad.sum()),
                    comparable=True,
                    independent=independent,
                    examples=[str(x) for x in common[bad][:10]],
                )
            )
    return out
