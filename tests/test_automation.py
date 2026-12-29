"""Use local-only calendars and fixtures. No external account or downloaded bars."""

from concurrent.futures import ThreadPoolExecutor
import json

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from afq import automation, data, feeds, forward, jobs, signals, supervision
from afq.api import app
from afq.policy import VERSION, CAPITAL
from afq.recheck import verify_prefix
from .test_pipeline import TOKEN, fixture, local_env


def seed(tmp_path, monkeypatch, month_end=False):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    bars = fixture(1530)
    cal = data.sessions(bars.date.min(), bars.date.max())
    n = (
        next(
            i for i in range(1450, 1500) if cal.index[i].month != cal.index[i + 1].month
        )
        if month_end
        else 1450
    )
    path = tmp_path / "base.parquet"
    bars[bars.date < cal.index[n]].to_parquet(path, index=False)
    _, meta = data.snapshot(tmp_path, path)
    return meta, cal.iloc[n:], bars


def batch(cal, bars, i=0):
    day = cal.index[i]
    csv = bars[bars.date == day].assign(
        available_at=(cal.close.iloc[i] + pd.Timedelta(minutes=2)).isoformat()
    )
    return str(day.date()), csv.to_csv(index=False).encode()


def move_clock(monkeypatch, cal, i=0):
    now = (cal.close.iloc[i] + pd.Timedelta(minutes=6)).isoformat()
    for module in (feeds, data, forward, automation):
        monkeypatch.setattr(module, "utc", lambda: now)


def test_automatic_training_inbox_replay_and_pause(tmp_path, monkeypatch):
    meta, cal, bars = seed(tmp_path, monkeypatch)
    api = "/api/v1/automation"
    settings = dict(snapshot_id=meta["snapshot"], source="fixture", epochs=1, every=5)
    monkeypatch.setattr(automation, "INTERVAL", 3600)
    with TestClient(app, headers={"Authorization": "Bearer " + TOKEN}) as client:
        assert not client.get(api).json()["configured"]
        assert (
            client.post(api + "/start", json=dict(settings, live=True)).status_code
            == 422
        )
        st = client.post(api + "/start", json=settings).raise_for_status().json()
        assert st["training"]["state"] == "queued"
        assert st["job"] == client.post(api + "/start", json=settings).json()["job"]
        assert len(jobs.jobs()) == 1
        assert jobs.run_one(st["job"])
        automation.tick()
        st = automation.status()
        rid = st["run"]
        assert rid and st["training"]["state"] == "done"
        assert signals.latest(rid)["source"] == "paper-replay"
        move_clock(monkeypatch, cal)
        day, raw = batch(cal, bars)
        url = api + "/bars/" + day + "?source=fixture"

        def submit(content):
            return client.post(
                url, content=content, headers={"content-type": "text/csv"}
            )

        assert submit(raw).raise_for_status().json()["duplicate"] is False
        assert submit(raw).json()["duplicate"]
        assert submit(raw + b"\n").status_code == 409
        assert (
            client.post(api + "/control", json=dict(action="pause", version=0)).json()[
                "enabled"
            ]
            is False
        )
        automation.tick()
        assert automation.status()["count"] == 0
        assert (
            client.post(
                api + "/control", json=dict(action="continue", version=0)
            ).status_code
            == 409
        )
        assert client.post(
            api + "/control", json=dict(action="continue", version=1)
        ).json()["enabled"]
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: automation.tick(), range(2)))
        assert automation.status()["count"] == 1, automation.status()
        current = client.get(f"/api/v1/paper/{rid}/signals").raise_for_status().json()
        assert current["source"] == "forward" and len(current["signals"]) == 3
        assert not current["executable"] and all(
            r["action"] == "观察" for r in current["signals"]
        )
        assert not client.get(f"/api/v1/paper/{rid}/review").json()["passed"]
        for i in range(1, 5):
            move_clock(monkeypatch, cal, i)
            date, raw = batch(cal, bars, i)
            (tmp_path / "inbox" / (date + ".csv")).write_bytes(raw)
            automation.tick()
        assert automation.status()["count"] == 5, automation.status()
        automation.tick()
        new = automation.status()
        assert new["submitted"] == 5 and new["job"] != st["job"]
        assert new["run"] == rid and not new["live_trading"]
        automation.tick()
        assert len(jobs.jobs()) == 2
        assert jobs.cancel(new["job"])
        automation.control(2, "retry")
        automation.tick()
        assert len(jobs.jobs()) == 3
        assert forward.status(rid)["forward_days"] == 5
        assert forward.status(rid)["qualified_days"] == 0
        assert len(client.get(f"/api/v1/paper/{rid}/days").json()) == 5
        # Directly alter the mutable account only inside this isolated database.
        v, state = forward.account(rid)
        state["ledger"]["cash"] -= 1
        with jobs.connect() as db:
            forward.replace(db, rid, v, state)
        with pytest.raises(ValueError, match="冻结"):
            forward.advance(rid, state["snapshot"])
        assert forward.status(rid)["frozen_reason"]


def attach(tmp_path, monkeypatch, meta, state):
    monkeypatch.setenv("AFQ_VALIDATION_MIN_EXCESS_BP","25")
    rid = "a" * 32
    report = {
        "run_id": rid,
        "snapshot": meta,
        "protocol": {"axis": meta["axis"], "version": VERSION},
        "diagnostics": {"direction_ok": True},
    }
    with jobs.connect() as db:
        jobs.sql(
            db, "INSERT INTO model_registry VALUES(?,?,?,?)", (rid, state, 3, "test")
        )
        if state == "paper":
            from .validation_fixture import sealed_approval
            sealed_approval(db, rid, 3, meta["axis"])
    ledger = forward.Ledger(CAPITAL, len(meta["axis"]))
    with jobs.connect() as db:
        cfg = dict(
            snapshot=meta["snapshot"],
            day=meta["end"],
            nav=CAPITAL,
            peak=CAPITAL,
            ledger=ledger.dump(),
            pending=None,
            axis=meta["axis"],
            forward_days=0,
        )
        jobs.sql(
            db,
            "INSERT INTO paper_accounts VALUES(?,?,?)",
            (rid, 0, forward.encode(cfg)),
        )
        if state == "paper":
            from .runtime_fixture import paper_grant
            paper_grant(db, "daily-"+rid)
    monkeypatch.setattr(jobs, "sealed_report", lambda _: report)

    def predict(run, report, axis, x, names, day, sid, stamp):
        return [
            dict(
                id=f"{run}-{day}-{s}-forward",
                symbol=s,
                decision=day,
                model="fold-4",
                snapshot=sid,
                probability=0.4 + 0.1 * j,
                expected_return=0.01,
                ensemble=float(j),
                q10=-0.05,
                as_of=stamp,
            )
            for j, s in enumerate(axis[:-1])
        ]

    monkeypatch.setattr(forward, "predict", predict)
    return rid, report


def test_unregistered_shadow_never_gets_credit(tmp_path, monkeypatch):
    meta, cal, bars = seed(tmp_path, monkeypatch, True)
    rid, report = attach(tmp_path, monkeypatch, meta, "shadow")
    cfg = automation.start(meta["snapshot"], "fixture", 1, 20)
    move_clock(monkeypatch, cal)
    day, raw = batch(cal, bars)
    feeds.publish(raw, day, "fixture")
    state = forward.advance(rid, feeds.next_batch(cfg)["snapshot"])
    assert state["forward_days"] == 1 and state["qualified_days"] == 0
    assert supervision.review(rid, report)["qualified"] == 0


@pytest.mark.parametrize("mode", ["paper", "shadow"])
def test_approved_month_end_next_open_and_risk_stop(tmp_path, monkeypatch, mode):
    meta, cal, bars = seed(tmp_path, monkeypatch, True)
    rid, report = attach(tmp_path, monkeypatch, meta, mode)
    if mode == "shadow":
        from afq import trials

        with jobs.connect() as db:
            trials.reserve(db, rid, meta["end"], meta["end"] + "T18:00:00Z")
    cfg = automation.start(meta["snapshot"], "fixture", 1, 20)
    for i in range(2):
        move_clock(monkeypatch, cal, i)
        d, raw = batch(cal, bars, i)
        feeds.publish(raw, d, "fixture")
        target = feeds.next_batch(cfg)
        cfg.update(snapshot=target["snapshot"], day=d)
        state = forward.advance(rid, cfg["snapshot"])
        assert state == forward.advance(rid, cfg["snapshot"])
        if i == 0:
            assert state["cash_cents"] == CAPITAL
            assert bool(state["outstanding"]) == (mode == "paper")
            if mode == "paper":
                assert state["outstanding"]["due"] == str(cal.index[1].date())
    with jobs.connect() as db:
        rec = json.loads(
            jobs.sql(
                db, "SELECT body FROM paper_days ORDER BY day DESC LIMIT 1"
            ).fetchone()["body"]
        )
    if mode == "paper":
        assert state["cash_cents"] < CAPITAL and sum(state["positions"].values()) > 0
        assert any(
            e.get("quantity") and e["decision"] == str(cal.index[0].date())
            for e in rec["events"]
        )
    else:
        assert state["qualified_days"] == 2 and not rec["events"]
        assert supervision.review(rid, report)["qualified"] == 2
    assert not supervision.review(rid, report)["passed"]
    frozen = forward.control(rid, state["version"], "freeze", "风控复核", "risk")
    assert frozen["qualified_days"] == 0
    assert supervision.review(rid, report)["qualified"] == 0


def test_contiguous_shadow_requires_mature_results_and_excess(tmp_path, monkeypatch):
    """A real 126-session window with a deliberately uninformative fixture predictor."""
    from afq.models import Forecast
    from afq.policy import FORWARD_MIN

    meta, _, _ = seed(tmp_path, monkeypatch)
    rid, report = attach(tmp_path, monkeypatch, meta, "shadow")
    raw, _ = data.reopen(tmp_path, meta["snapshot"])
    panel, names, x, y = data.features(raw)
    dates = panel["close"].index[-FORWARD_MIN:]
    cal = data.sessions(dates[0], dates[-1])
    symbols = meta["axis"][:-1]
    _, account = forward.account(rid)

    from afq import trials

    before = str((dates[0] - pd.Timedelta(days=1)).date())
    with jobs.connect() as db:
        trials.reserve(db, rid, before, before + "T17:00:00Z")
    report["protocol"]["execution_checks"] = True

    # Immutable synthetic days allow an independent mature-label recomputation.
    def predictions():
        shape = (len(dates), len(symbols))
        return {
            k: np.full(shape, v)
            for k, v in {
                "ensemble": 0.5,
                "probability": 0.6,
                "expected_return": 0.0,
                "q10": -0.1,
                "lightgbm": 0.5,
                "tcn": 0.2,
            }.items()
        }

    class Neutral:
        def predict(self, features, indices, columns):
            assert len(indices) == FORWARD_MIN and columns == names
            return predictions()

    monkeypatch.setattr(Forecast, "reload", lambda *a: Neutral())
    preds = predictions()
    with jobs.connect() as db:
        for i, d in enumerate(dates):
            day = str(d.date())
            sid = meta["snapshot"] if i == len(dates) - 1 else f"{i:020x}"
            recorded = (cal.close.iloc[i] + pd.Timedelta(minutes=10)).isoformat()
            record = dict(
                day=day,
                qualified=True,
                prospective=True,
                timely=True,
                model_state="shadow",
                recorded_at=recorded,
                risk_epoch=0,
                reconciled=True,
                nav_cents=CAPITAL,
                cash_cents=CAPITAL,
                receivable_cents=0,
                positions=account["ledger"]["qty"],
            )
            jobs.sql(
                db,
                "INSERT INTO paper_days VALUES(?,?,?,?)",
                (rid, day, sid, forward.encode(record)),
            )
            for j, s in enumerate(symbols):
                pid = f"{rid}-{day}-{s}-forward"
                p = dict(
                    id=pid,
                    eligible=True,
                    decision=day,
                    symbol=s,
                    model="fold-4",
                    recorded_at=recorded,
                    snapshot=sid,
                    **{k: float(v[i, j]) for k, v in preds.items()},
                )
                forward.insert_predictions(db, rid, [p])
            if i == len(dates) - 1:
                # Simulate interrupted settlement without rewriting frozen outcomes.
                break
            forward.mature(
                db,
                rid,
                panel["close"].index[: len(x) - len(dates) + i + 1],
                meta["axis"],
                y,
                sid,
                recorded,
            )
    with pytest.raises(ValueError, match="到期预测"):
        supervision.review(rid, report)
    with jobs.connect() as db:
        forward.mature(db, rid, panel["close"].index, meta["axis"], y, sid, recorded)
    result = supervision.review(rid, report)
    assert result["qualified"] == 126 and result["diagnostics"]["count"] == 106 * len(
        symbols
    )
    assert not result["passed"] and not result["diagnostics"]["direction_ok"]
    assert result["ensemble"]["trades"] > 0 and result["interval"]["excess"] == 0
    assert not result["sealed"]
    supervision.finalize(rid, report)
    supervision.finalize(rid, report)
    assert supervision.review(rid, report)["sealed"]
    with jobs.connect() as db:
        assert (
            jobs.sql(db, "SELECT count(*) AS n FROM forward_verdicts").fetchone()["n"]
            == 1
        )


def test_bad_feed_blocked_and_no_lookahead(tmp_path, monkeypatch):
    meta, cal, bars = seed(tmp_path, monkeypatch)
    cfg = automation.start(meta["snapshot"], "fixture", 1, 20)
    move_clock(monkeypatch, cal)
    d, raw = batch(cal, bars)
    with pytest.raises(ValueError):
        feeds.publish(raw, d, "other")
    with pytest.raises(ValueError):
        feeds.publish(raw.replace(b"FIXA", b"FIXB"), d, "fixture")
    with pytest.raises(ValueError):
        feeds.publish(batch(cal, bars, 1)[1], batch(cal, bars, 1)[0], "fixture")
    assert feeds.next_batch(cfg) is None
    base, _ = data.reopen(tmp_path, cfg["snapshot"])
    panel, names, x, _ = data.features(base)
    x[-10, 0, 0] = 9999
    with pytest.raises(AssertionError):
        verify_prefix(
            base, panel["open"].index, np.array([len(x) - 10]), x, None, names, {}
        )
