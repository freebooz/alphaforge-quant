"""Lock cross-sectional observations before the next open. Never fit on a settlement."""

from .rooms import current as room_context
import json

import numpy as np
import pandas as pd

from . import center_rights, feeds, jobs, outcomes, validation
from .data import digest, features, reopen, sessions, symbol_axis, utc, validate
from .factor_jobs import PURPOSES, encode, read_report
from .factor_engine import HORIZONS
from .jobs import sql


def verified_chain(db, meta, earliest):
    """Walk backwards only over the observation interval. The seed is warm-up."""
    if not meta.get("feed"):
        return
    center_rights.snapshot(meta, *PURPOSES)
    head = meta
    source = head["feed"].get("source")
    if "bars" not in center_rights.CAPABILITIES.get(source, ()):
        return
    center_rights.require((source,), *PURPOSES)
    raw, stored = reopen(jobs.data_root(), head["snapshot"])
    if head != stored:
        raise ValueError("前瞻快照清单已变化")
    now = pd.Timestamp(utc())
    seen = set()
    while head["end"] >= earliest:
        feed = head.get("feed") or {}
        day = head["end"]
        if (
            head["snapshot"] in seen
            or not feed.get("parent")
            or "archive" in feed
            or feed.get("lane") != "timely"
            or feed.get("day") != day
            or feed.get("source") != source
            or feed.get("stream_id") != feeds.stream(feed)
            or head.get("dataset")
            or head.get("calendar") != room_context.get().exchange
        ):
            return
        seen.add(head["snapshot"])
        saved = sql(
            db,
            """SELECT f.*,c.chosen_at FROM feed_candidates f JOIN feed_choices c
                  ON f.stream_id=c.stream_id AND f.day=c.day AND f.lane=c.lane AND f.sha256=c.sha256
                  WHERE f.stream_id=? AND f.day=? AND f.lane='timely' AND c.parent_id=?""",
            (feed["stream_id"], day, feed["parent"]),
        ).fetchone()
        if (
            not saved
            or saved["proof"] is not None
            or any(feed.get(k) != saved[k] for k in ("received", "sha256", "source"))
            or digest(payload := saved["payload"].encode("utf8")) != saved["sha256"]
        ):
            return
        close, opened, _ = feeds.clock(day)
        received = pd.Timestamp(saved["received"])
        chosen = pd.Timestamp(saved["chosen_at"])
        created = pd.Timestamp(head["created"])
        if (
            any(t.tzinfo is None for t in (received, chosen, created))
            or not close <= received <= chosen <= created < opened
            or created > now
            or chosen < close + pd.Timedelta(minutes=5)
        ):
            return
        parent, prior = reopen(jobs.data_root(), feed["parent"])
        axis = symbol_axis(parent.symbol.unique())
        if (
            "member" not in raw
            or set(raw.columns) != set(parent.columns)
            or not head.get("point_in_time")
            or prior.get("axis") != axis
            or prior.get("calendar") != room_context.get().exchange
            or sorted(prior["symbols"]) != sorted(axis)
            or head.get("axis") != axis
            or sorted(head["symbols"]) != sorted(axis)
            or head["rows"] != len(raw)
            or prior["rows"] != len(parent)
            or head["start"] != prior["start"]
            or str(parent.date.max().date()) != prior["end"]
            or feeds.clock(prior["end"])[2] != day
        ):
            return
        batch = feeds.decode(payload, day, parent)
        if batch.available_at.max() > received:
            return
        try:
            # Validation canonicalizes the field order after the first append.
            # Keep row order, symbols, and every stored value exact.
            pd.testing.assert_frame_equal(
                raw.loc[:, parent.columns],
                pd.concat([parent, batch], ignore_index=True),
                check_exact=True,
                check_dtype=False,
            )
        except AssertionError:
            return
        yield head, raw, saved["chosen_at"]
        head, raw = prior, parent


def verified_bars(meta, db=None):
    if not meta.get("feed"):
        return None
    if db is None:
        with jobs.connect() as conn:
            return verified_bars(meta, conn)
    item = next(verified_chain(db, meta, meta["end"]), None)
    return item[1] if item else None


def prepare(meta, rows, read, h, active):
    try:
        raw = verified_bars(meta)
    except ValueError as exc:
        return dict(state="BLOCKED", reason=str(exc)[:180])
    if raw is None:
        return dict(
            state="BLOCKED", reason="缺少已授权、及时冻结且与追加行情一致的原始收据"
        )
    latest = raw.loc[raw.date == pd.Timestamp(meta["end"])].set_index("symbol")
    expected = latest.loc[meta["axis"][:-1], "member"].to_numpy(bool)
    if not np.array_equal(active, expected):
        raise ValueError("登记时的历史成分与研究截面不一致")
    end = pd.Timestamp(meta["end"])
    cal = sessions(end, end + pd.Timedelta(days=2 * h + 30))
    if end not in cal.index or len(cal) <= h:
        raise ValueError("交易日历不足，禁止登记")
    if not cal.close.iloc[0] <= pd.Timestamp(utc()) < cal.open.iloc[1]:
        return dict(state="BLOCKED", reason="已错过下一交易日开盘前的登记窗口")
    scores = {}
    for row in rows:
        if row["veto"] or row["alerts"]:
            continue
        x = row["direction"] * read(row)[-1]
        if np.isfinite(x[active]).all() and active.sum() >= 3 and np.ptp(x[active]) > 0:
            scores[row["id"]] = [float(v) if a else None for a, v in zip(active, x)]
    if not scores:
        return dict(state="BLOCKED", reason="无通过筛选且可观察的截面")
    return dict(
        state="PENDING",
        receipt=meta["feed"]["sha256"],
        scores=scores,
        origin=meta["end"],
        entry=str(cal.index[1].date()),
        deadline=cal.open.iloc[1].isoformat(),
        maturity=str(cal.index[h].date()),
        horizon=h,
    )


def record(db, jid, seal, report):
    item = report.get("prospective", {})
    if item.get("state") != "PENDING":
        return
    meta = report["meta"]
    if item["horizon"] not in HORIZONS or item["origin"] != meta["end"]:
        raise ValueError("登记日期或期限无效")
    end = pd.Timestamp(meta["end"])
    cal = sessions(end, end + pd.Timedelta(days=2 * item["horizon"] + 30))
    if (
        pd.Timestamp(item["deadline"]) != cal.open.iloc[1]
        or item["entry"] != str(cal.index[1].date())
        or item["maturity"] != str(cal.index[item["horizon"]].date())
    ):
        raise ValueError("登记时间与交易日历不一致")
    if verified_bars(meta, db) is None or item.get("receipt") != meta["feed"]["sha256"]:
        raise ValueError("登记前收据复核未通过")
    if (
        digest(encode(report).encode()) != seal
        or read_report(jid, seal)["prospective"] != item
    ):
        raise ValueError("登记数据与研究封存不符")
    issued = utc()
    if not pd.Timestamp(meta["created"]) <= pd.Timestamp(issued) < cal.open.iloc[1]:
        raise ValueError("已过开盘时间，禁止事后登记")
    if not sql(
        db,
        """INSERT INTO factor_forecasts(study,sid,issued,origin,entry,maturity,horizon,seal)
           VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(sid,horizon) DO NOTHING""",
        (
            jid,
            report["meta"]["snapshot"],
            issued,
            item["origin"],
            item["entry"],
            item["maturity"],
            item["horizon"],
            seal,
        ),
    ).rowcount:
        raise ValueError("同快照同期限已有冻结观察，禁止重复登记")


def reconcile(db, meta):
    """Only append descendants with an unchanged prefix may settle a frozen study."""
    from .factor_study import rank_ic

    pending = sql(
        db,
        """SELECT f.* FROM factor_forecasts f
        JOIN factor_studies j ON j.id=f.study AND j.state='done' AND j.sid=f.sid AND j.seal=f.seal
        LEFT JOIN factor_settlements s ON f.study=s.study
        WHERE f.maturity<=? AND s.study IS NULL ORDER BY f.maturity""",
        (meta["end"],),
    ).fetchall()
    if not pending:
        return
    receipts = {}
    raw = None
    for head, frame, chosen in verified_chain(
        db, meta, min(r["origin"] for r in pending)
    ):
        if raw is None:
            raw = frame
        receipts[head["snapshot"]] = dict(
            day=head["end"], sha=head["feed"]["sha256"], chosen=chosen
        )
    pending = [r for r in pending if r["sid"] in receipts]
    if not pending:
        return
    panel = features(validate(raw))[0]
    active = validation.eligibility(panel)
    dates = panel["close"].index
    labels = outcomes.horizon_targets(
        panel, active, sorted(set(r["horizon"] for r in pending))
    )
    for row in pending:
        report = read_report(row["study"], row["seal"])
        forecast = report["prospective"]
        original, prior = reopen(jobs.data_root(), row["sid"])
        center_rights.snapshot(prior, *PURPOSES)
        h = row["horizon"]
        t = dates.get_loc(pd.Timestamp(row["origin"]))
        if (
            prior != report["meta"]
            or prior["axis"] != meta["axis"]
            or not raw.loc[raw.date <= dates[t]]
            .reset_index(drop=True)
            .equals(original.reset_index(drop=True))
            or pd.Timestamp(row["issued"]) < pd.Timestamp(prior["created"])
            or pd.Timestamp(row["issued"]) >= pd.Timestamp(forecast["deadline"])
            or pd.Timestamp(forecast["deadline"]) != feeds.clock(row["origin"])[1]
            or forecast.get("receipt") != receipts[row["sid"]]["sha"]
            or forecast["origin"] != row["origin"]
            or forecast["entry"] != row["entry"]
            or forecast["maturity"] != row["maturity"]
            or forecast["horizon"] != h
            or str(dates[t + 1].date()) != forecast["entry"]
            or str(dates[t + h].date()) != forecast["maturity"]
        ):
            raise ValueError("前瞻观察版本、数据前缀或到期日不一致")
        y = labels[h]["return"][t]
        results = {}
        for key, scores in forecast["scores"].items():
            x = np.array(scores, float)
            value = rank_ic(x[None, :], y[None, :])[0]
            results[key] = float(value) if np.isfinite(value) else None
        body = encode(
            dict(
                origin=row["origin"],
                maturity=row["maturity"],
                source=row["seal"],
                sha=meta["sha256"],
                sid=meta["snapshot"],
                receipts=[
                    r
                    for r in reversed(list(receipts.values()))
                    if row["origin"] <= r["day"] <= row["maturity"]
                ],
                rank=results,
                formal=False,
            )
        )
        sql(
            db,
            """INSERT INTO factor_settlements VALUES(?,?,?,?,?)
               ON CONFLICT(study) DO NOTHING""",
            (row["study"], meta["snapshot"], utc(), body, digest(body.encode())),
        )


def ledger(db):
    result = []
    for row in sql(
        db,
        """SELECT f.study,f.sid,f.origin,f.issued,f.entry,f.maturity,f.horizon,
                      f.seal,s.observed,s.result,s.sha,s.sid AS settled_sid,
                      j.seal AS registered_seal,j.sid AS registered_sid FROM factor_forecasts f
                      LEFT JOIN factor_studies j ON j.id=f.study AND j.state='done'
                      LEFT JOIN factor_settlements s ON f.study=s.study
                      ORDER BY f.issued DESC LIMIT 100""",
    ):
        r = dict(row)
        if r.pop("registered_seal") != r["seal"] or r.pop("registered_sid") != r["sid"]:
            raise ValueError("前瞻登记与研究封签不一致")
        if r["horizon"] not in HORIZONS:
            raise ValueError("前瞻登记期限无效")
        end = pd.Timestamp(r["origin"])
        cal = sessions(end, end + pd.Timedelta(days=2 * r["horizon"] + 30))
        if (
            cal.index[0] != end
            or r["entry"] != str(cal.index[1].date())
            or r["maturity"] != str(cal.index[r["horizon"]].date())
            or not cal.close.iloc[0] <= pd.Timestamp(r["issued"]) < cal.open.iloc[1]
        ):
            raise ValueError("前瞻登记与交易日历不一致")
        if r["result"]:
            body = json.loads(r["result"])
            if (
                digest(r["result"].encode()) != r["sha"]
                or body.get("source") != r["seal"]
                or body.get("origin") != r["origin"]
                or body.get("maturity") != r["maturity"]
                or body.get("sid") != r["settled_sid"]
                or len(body.get("receipts", [])) != r["horizon"] + 1
                or pd.Timestamp(r["observed"]) < feeds.clock(r["maturity"])[0]
            ):
                raise ValueError("到期观察记录不一致")
            r["result"] = body
        result.append(r)
    return result
