"""Immutable Parquet revisions. A database commit publishes a complete partition."""

from __future__ import annotations
import json
from uuid import uuid4

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from . import jobs, public_data as pub
from .data import sessions, load, digest, utc
from .history import checksum


def engine():
    return duckdb.connect(
        config={
            "threads": 2,
            "memory_limit": "512MB",
            "preserve_insertion_order": False,
        }
    )


def archive_source(root):
    m = load(root / "history/latest.json")
    base = root / "raw/history"
    src = base / m["raw_cache"]
    if src.resolve().parent != base.resolve():
        raise ValueError("归档越界")
    files = [
        "prices.parquet",
        "membership_intervals.parquet",
        "no_trade_days.csv",
        "recycled_tickers.csv",
    ]
    checks = {}
    for file in files:
        checks[file] = checksum(src / file)
        if m["sources"][file]["sha256"] != checks[file]:
            raise ValueError("归档校验失败")
    return src, dict(
        sha=digest(json.dumps(checks, sort_keys=True).encode()),
        source_files=checks,
        archive=m["snapshot"],
        received=m["created"],
        bytes=sum((src / f).stat().st_size for f in files),
        downloaded=0,
    )


def frames(out, name, frame):
    frame.to_parquet(out / (name + ".parquet"), index=False, compression="zstd")


def build_archive(src, out, start):
    """Coverage denominators use observed spans and historical index intervals separately."""
    with engine() as db:
        db.from_parquet(str(src / "prices.parquet")).create_view("bars")
        first, last, total = db.execute(
            "select min(date),max(date),count(*) from bars"
        ).fetchone()
        first = max(str(first.date()), start)
        last = str(last.date())
        days = sessions(first, last).index
        db.register("days", pd.DataFrame(dict(d=days, n=range(len(days)))))
        db.register(
            "halts",
            pd.read_csv(
                src / "no_trade_days.csv", parse_dates=["date"]
            ).drop_duplicates(["ticker", "date"]),
        )
        db.register(
            "recycled",
            pd.read_csv(src / "recycled_tickers.csv")
            .ticker.drop_duplicates()
            .to_frame(),
        )
        db.from_parquet(str(src / "membership_intervals.parquet")).create_view(
            "members"
        )
        db.sql("""create temp table index_days as select ticker,min(d) since,max(d) until_day,count(*) slots
          from members m join days on d>=m.start and (m."end" is null or d<m."end") group by ticker""")
        bounds = db.sql(
            """select ticker,min(date) as first_day,max(date) last_day,count(*) raw_n
                    from bars where date>=? group by ticker order by ticker""",
            params=[first],
        ).df()
        names = bounds.ticker.tolist()
        stats = []
        gaps = []
        for pos in range(0, len(names), 64):
            db.register("batch", bounds.iloc[pos : pos + 64])
            db.sql(
                """create or replace temp table checked as
              with raw as (select b.*,n,h.kind is not null as blocked,r.ticker is not null as recycled,
                 count(*) over(partition by b.ticker,b.date) as copies
                 from bars b join batch using(ticker) left join days on b.date=d
                 left join halts h on b.ticker=h.ticker and b.date=h.date left join recycled r on r.ticker=b.ticker
                 where b.date>=?),
              flags as (select *,coalesce(n is not null and not blocked and not recycled and copies=1
                and source not like '%patch%' and source not like '%splice%' and isfinite(close) and close>0,false) priced from raw)
              select *,coalesce(priced and isfinite(open) and isfinite(low) and isfinite(high) and isfinite(volume)
                 and low>0 and high>=greatest(open,close) and low<=least(open,close) and volume>0
                 and isfinite(dividends) and dividends>=0 and isfinite(stock_splits) and stock_splits>=0,false) full_bar from flags""",
                params=[first],
            )
            stats.append(
                db.sql("""with s as (select ticker,min(date) first_day,max(date) last_day,min(n) lo,max(n) hi,
               count(*) as records,countif(priced) priced_days,countif(full_bar) complete_days,
               countif(blocked) blocked_days,countif(copies>1) duplicates,countif((stock_splits>0 and stock_splits<>1) or dividends>0) actions,
               countif(stock_splits>0 and stock_splits<>trunc(stock_splits)) unusual_actions,
               string_agg(distinct source,',' order by source) sources
               from checked group by ticker)
               select s.* exclude(lo,hi),coalesce(hi-lo+1,0) as expected,
               round(100.0*complete_days/nullif(hi-lo+1,0),3) completeness,coalesce(slots,0) member_sessions
               from s left join index_days using(ticker)""").df()
            )
            gaps.append(
                db.sql("""with span as (select ticker,min(n) lo,max(n) hi from checked group by ticker),
             points as (select ticker,n from checked where full_bar union all select ticker,lo-1 from span
                         union all select ticker,hi+1 from span),
             lagged as (select ticker,n,lag(n) over(partition by ticker order by n) prev from points)
             select ticker,a.d as start_day,b.d as end_day,l.n-prev-1 as missing
             from lagged l join days a on a.n=prev+1 join days b on b.n=l.n-1 where l.n>prev+1""").df()
            )
        coverage = pd.concat(stats, ignore_index=True).sort_values("ticker")
        gaps = pd.concat(gaps, ignore_index=True).sort_values(["ticker", "start_day"])
        if gaps.missing.sum() != coverage.expected.sum() - coverage.complete_days.sum():
            raise ValueError("缺口对账失败")
        frames(out, "coverage", coverage)
        frames(out, "gaps", gaps)
        frames(
            out, "intervals", db.sql("select * from members order by ticker,start").df()
        )
        return dict(
            rows=int(coverage.records.sum()),
            total=total,
            first=first,
            last=last,
            securities=len(coverage),
            expected=int(coverage.expected.sum()),
            close_days=int(coverage.priced_days.sum()),
            full=int(coverage.complete_days.sum()),
            gaps=len(gaps),
            missing=int(gaps.missing.sum()),
            actions=int(coverage.actions.sum()),
            unusual=int(coverage.unusual_actions.sum()),
            zero=int((coverage.complete_days == 0).sum()),
            basis="vendor-native, not execution units",
            calendar="XNYS",
            scope="within observed span",
            raw_cache=src.name,
        )


def write_facts(path, out):
    writer = None
    count = 0
    try:
        for batch in pub.filings(path):
            table = pa.Table.from_pandas(batch, preserve_index=False)
            if writer is None:
                writer = pq.ParquetWriter(
                    out / "data.parquet", table.schema, compression="zstd"
                )
            writer.write_table(table)
            count += len(batch)
    finally:
        if writer:
            writer.close()
    if not count:
        raise ValueError("没有财务事实")
    with engine() as db:
        db.from_parquet(str(out / "data.parquet")).create_view("facts")
        a, b, n, filings = db.execute(
            "select min(ddate),max(ddate),count(distinct cik),count(distinct adsh) from facts"
        ).fetchone()
    return dict(
        rows=count,
        first=a,
        last=b,
        issuers=n,
        filings=filings,
        basis="as filed, SEC XBRL",
    )


def latest(db, stream, cutoff=None):
    row = jobs.sql(
        db,
        "SELECT manifest FROM center_parts WHERE stream=?"
        + (" AND committed<=? AND received<=?" if cutoff else "")
        + " ORDER BY revision DESC LIMIT 1",
        (stream, cutoff, cutoff) if cutoff else (stream,),
    ).fetchone()
    return json.loads(row["manifest"]) if row else None


def partfile(root, m, name="data", verify=False):
    f = root / "parts" / m["id"] / (name + ".parquet")
    if verify and checksum(f) != m["files"][name]:
        raise ValueError("分区摘要异常")
    return f


def publish(db, m, *, frame=None):
    from . import center_metrics, center_recovery
    stream = m["stream"]
    prior = latest(db, stream)
    if (
        prior
        and prior["sha"] == m["sha"]
        and (not m.get("rebuilt_from") or prior["id"] == m["id"])
    ):
        center_metrics.batch(db, prior, prior)
        return prior
    if m.get("rebuilt_from") and (not prior or prior["id"] != m["rebuilt_from"]):
        raise ValueError("已发布更新版本，禁止过期修复覆盖")
    m.update(
        revision=prior["revision"] + 1 if prior else 1,
        committed=utc(),
        previous=prior["id"] if prior else None,
    )
    center_recovery.inspect(db, m, prior)
    jobs.sql(
        db,
        "INSERT INTO center_parts VALUES(?,?,?,?,?,?,?,?,?)",
        (
            m["id"],
            stream,
            m["provider"],
            m["revision"],
            m["sha"],
            m["received"],
            m["committed"],
            m["rows"],
            json.dumps(m, allow_nan=False),
        ),
    )
    from .center_governance import review, query, event

    verified = review(db, m)["verified"]
    center_metrics.batch(db, m, prior, frame=frame, verified=verified)
    center_recovery.observe(db, m, verified)
    if m.get("rebuilt_from"):
        from .center_governance import integrity

        if not integrity(m):
            raise ValueError("重建分区未通过原始凭据核验")
        event(
            db,
            "restored",
            m["id"],
            dict(stream=stream, previous=prior["id"], sha=m["sha"]),
        )
        if not center_recovery.reasons(m, True) and not any(
            m.get(k)
            for k in (
                "gaps",
                "gaps_to_check",
                "rejected",
                "missing_symbols",
                "uncovered",
            )
        ):
            jobs.sql(
                db,
                "UPDATE center_demands SET state='resolved',changed=? WHERE origin='audit' AND target=?",
                (m["committed"], prior["id"]),
            )
    if prior and not stream.startswith(("live/", "push/", "quote/")):
        dependents = query(
            db,
            "SELECT consumer,target,first_day,last_day,symbols FROM center_dependencies WHERE part_id=?",
            (prior["id"],),
        )
        for link in dependents:
            event(db, "revalidation", m["id"], dict(link, previous=prior["id"]))
        affected = [
            dict(x)
            for x in jobs.sql(db, "SELECT run_id,state FROM model_registry").fetchall()
        ]
        jobs.sql(
            db,
            "INSERT INTO center_impacts VALUES(?,?,?,?,?)",
            (
                m["id"],
                stream,
                prior["id"],
                json.dumps(
                    dict(
                        review=affected,
                        confirmed_dependencies=dependents,
                        scope="potential",
                        stages=[
                            "factors",
                            "training",
                            "strategy",
                            "backtest",
                            "profit",
                            "paper",
                        ],
                    )
                ),
                m["committed"],
            ),
        )
    return m


def process(root, key, provider, payload, prior=None):
    start = payload.get("start", "1900-01-01")
    if key == "archive":
        src, receipt = archive_source(root.parent)
        receipt["sha"] = digest((receipt["sha"] + start + "coverage-v3").encode())
        receipt["requested_start"] = start
    elif provider in ("nasdaq", "cboe", "fred", "treasury", "fed", "sec", "bls", "bea"):
        src, receipt = pub.fetch(root, key)
    else:
        from .vendors import fetch

        src, receipt = fetch(root, provider, payload)
    rebuild = False
    if prior and prior["sha"] == receipt["sha"]:
        try:
            for name in prior["files"]:
                partfile(root, prior, name, True)
            return prior, receipt["downloaded"]
        except (ValueError, OSError):
            if key != "archive" and checksum(src) != receipt["sha"]:
                raise ValueError("原始凭据不可用")
            rebuild = True
    uid = uuid4().hex
    out = root / "parts" / uid
    out.mkdir(parents=True)
    details = {}
    if key == "archive":
        details = build_archive(src, out, start)
    elif provider == "sec":
        details = write_facts(src, out)
    else:
        if provider in ("nasdaq", "cboe", "fred", "treasury", "fed", "bls", "bea"):
            df = pub.series(src, key)
            if provider == "bls" and df.attrs.get("missing_months"):
                details["missing_months"] = df.attrs["missing_months"]
            if key.startswith("volume/"):
                details.update(
                    feed="us-equities-exchanges-trf-eod",
                    basis="shares/USD/trades",
                    op="volume",
                )
        else:
            from .vendors import normalize

            df, details = normalize(src, provider, payload)
            if details.get("frame") == "1Day" and len(df):
                from .center_quality import price_checks

                with jobs.connect() as db:
                    details["comparisons"] = price_checks(db, key, df, details)
        if "invalid" in df:
            bad = df.pop("invalid")
            if bad.any():
                frames(out, "rejected", df.loc[bad])
                details["rejected"] = int(bad.sum())
                df = df.loc[~bad].copy()
        if df.empty and key != "halts" and not details.get("empty_ok"):
            raise ValueError("无有效记录")
        if key == "directory":
            if prior and pd.Timestamp(df["at"].min()) < pd.Timestamp(prior["first"]):
                raise ValueError("名录版本回退")
            if prior and len(df) < prior["rows"] * 0.85:
                raise ValueError("名录骤减，待核验")
            details.update(
                etfs=int((df.etf == "Y").sum()),
                venues=df.exchange.value_counts().to_dict(),
            )
            if prior:
                old = pd.read_parquet(partfile(root, prior, verify=True)).set_index(
                    "symbol"
                )
                new = df.set_index("symbol")
                same = old.index.intersection(new.index)
                change = (
                    old.loc[same, ["exchange", "name", "etf"]]
                    != new.loc[same, ["exchange", "name", "etf"]]
                ).any(axis=1)
                updates = [
                    (k, s)
                    for k, symbols in [
                        ("appeared", new.index.difference(old.index)),
                        ("absent", old.index.difference(new.index)),
                        ("changed", same[change]),
                    ]
                    for s in symbols
                ]
                details["changes"] = len(updates)
                frames(
                    out, "changes", pd.DataFrame(updates, columns=["change", "symbol"])
                )
        times = df.get("date", df.get("at"))
        details.update(rows=len(df))
        if times is not None and len(df):
            details.update(first=str(times.min()), last=str(times.max()))
        frames(out, "data", df)
    return dict(
        id=uid,
        stream=key,
        provider=provider,
        **receipt,
        **details,
        **({"rebuilt_from": prior["id"]} if rebuild else {}),
        files={p.stem: checksum(p) for p in out.glob("*.parquet")},
        forward_eligible=False,
    ), receipt["downloaded"]
