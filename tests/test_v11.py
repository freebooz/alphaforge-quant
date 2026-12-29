"""V1.1 controls tested in isolated stores with no external prices or account."""

import pandas as pd

import pytest
import torch
from fastapi.testclient import TestClient
from afq import automation, feeds, forward, jobs, trials, validation
from afq.models import losses
from afq.api import app
from afq.policy import CAPITAL, FORWARD_MIN, TRIAL_BUDGET
from .test_pipeline import TOKEN, local_env
from .test_automation import seed, batch, move_clock, attach


@pytest.mark.parametrize("first", ["timely", "archive"])
def test_lane_priority_and_restart(tmp_path, monkeypatch, first):
    meta, cal, bars = seed(tmp_path, monkeypatch)
    cfg = automation.start(meta["snapshot"], "fixture", 1, 20)
    move_clock(monkeypatch, cal)
    day, raw = batch(cal, bars)

    def backfill():
        feeds.publish(raw + b"\n", day, "fixture", archive={"latest": day})

    if first == "archive":
        backfill()
        assert feeds.inventory(cfg, day)["awaiting_timely"]
        assert feeds.next_batch(cfg) is None
    feeds.publish(raw, day, "fixture")
    if first == "timely":
        backfill()
    chosen = feeds.next_batch(cfg)
    assert chosen["feed"]["lane"] == "timely"
    assert feeds.timely(
        chosen,
        meta["snapshot"],
        cal.close.iloc[0] + pd.Timedelta(minutes=7),
        cal.close.iloc[0],
        cal.open.iloc[1],
    )
    assert len(feeds.inventory(cfg, day)["receipts"]) == 2
    jobs.migrate()
    assert feeds.next_batch(cfg)["snapshot"] == chosen["snapshot"]
    with pytest.raises(ValueError, match="冲突"):
        feeds.publish(raw + b"\n", day, "fixture")


def test_archive_cannot_fill_pending_or_replace_selection(tmp_path, monkeypatch):
    meta, cal, bars = seed(tmp_path, monkeypatch, True)
    rid, _ = attach(tmp_path, monkeypatch, meta, "paper")
    cfg = automation.start(meta["snapshot"], "fixture", 1, 20)
    move_clock(monkeypatch, cal)
    day, raw = batch(cal, bars)
    feeds.publish(raw, day, "fixture")
    snap = feeds.next_batch(cfg)
    cfg.update(snapshot=snap["snapshot"], day=day)
    assert forward.advance(rid, cfg["snapshot"])["outstanding"]
    move_clock(monkeypatch, cal, 2)
    day, raw = batch(cal, bars, 1)
    feeds.publish(raw, day, "fixture", archive={"latest": day})
    chosen = feeds.next_batch(cfg)
    feeds.publish(raw + b"\n", day, "fixture")
    assert feeds.next_batch(cfg)["snapshot"] == chosen["snapshot"]
    st = forward.advance(rid, chosen["snapshot"])
    assert st["cash_cents"] == CAPITAL and not st["outstanding"] and st["frozen_reason"]
    assert st["qualified_days"] == 0 and not sum(st["positions"].values())


def test_pit_inactive_samples_cannot_affect_loss():
    pred = torch.linspace(-1, 1, 24).view(2, 3, 4).requires_grad_()
    y = torch.tensor([[0.1, 0.0, -0.1], [-0.2, -0.1, 0.3]])
    active = torch.tensor([[True, True, False], [False, True, True]])
    original = losses(pred, y, active)
    original.sum().backward()
    assert not pred.grad[~active].any()
    y[~active] = 200
    assert torch.equal(original, losses(pred, y, active))
    with pytest.raises(ValueError):
        losses(pred, y, ~torch.ones_like(active))


def test_research_budget_survives_cancel_and_lost_lease(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    jid = jobs.submit("budget", 1, True)
    assert jobs.submit("budget", 1, True) == jid
    assert jobs.claim(jid)[2]["trial"]["ordinal"] == 1
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE jobs SET lease=0")
        jobs.sql(db, "UPDATE trial_counters SET attempts=?", (TRIAL_BUDGET,))
    assert jobs.claim(jid)[2]["trial"]["exploratory"]
    jobs.cancel(jid)
    audit = trials.summary()
    assert audit["attempts"] == 2 and audit["trials"][0]["attempts"] == 2
    with pytest.raises(ValueError, match="冻结登记"):
        with jobs.connect() as db:
            trials.begin(db, jid, "bad", "{}")


def test_holdout_no_overlap_or_regrading(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()

    def reserve(r, d):
        with jobs.connect() as db:
            trials.reserve(db, r, d, "2025-01-02T15:00:00Z")

    reserve("a", "2024-06-01")
    plan = trials.plan("a")
    assert trials.protected("2024-06-01", plan["first_day"])
    assert not trials.protected("2024-01-01", "2025-01-02")
    assert plan["first_day"] == "2025-01-03"
    assert trials.eligible_slot("a", plan["first_day"], 0)
    assert not trials.eligible_slot("a", plan["first_day"], 1)
    assert not trials.eligible_slot("a", plan["last_day"], 0)
    assert not trials.eligible_slot("b", plan["first_day"], 0)
    with pytest.raises(ValueError, match="重叠"):
        reserve("b", "2025-03-10")
    assert trials.plan("b") is None
    reserve("c", plan["last_day"])
    with jobs.connect() as db:
        assert (
            jobs.sql(db, "SELECT count(*) n FROM forward_slots").fetchone()["n"]
            == 2 * FORWARD_MIN
        )
        trials.finish(db, "a", {"passed": False})
        trials.finish(db, "a", {"passed": False})
    assert not trials.protected(plan["first_day"], plan["last_day"])
    assert not trials.eligible_slot("a", plan["first_day"], 0)
    with pytest.raises(ValueError, match="封存"):
        with jobs.connect() as db:
            trials.finish(db, "a", {"passed": True})


def test_cost_drag_and_open_stress():
    from afq import data, research
    from .test_pipeline import fixture

    panel, *_ = data.features(data.validate(fixture(320)))
    args = (panel, {}, 180, 319, "equal")
    first = research.replay(*args)
    late = research.replay(*args, delay=1)
    dates = panel["close"].index
    assert late["events"][0]["decision"] == first["events"][0]["decision"]
    assert (
        dates.get_loc(late["events"][0]["day"])
        == dates.get_loc(first["events"][0]["day"]) + 1
    )
    assert late["decisions"][0]["quantity"] == first["decisions"][0]["quantity"]
    assert research.replay(*args, gap_bps=600)["metrics"]["rejects"] > 0
    with pytest.raises(ValueError):
        research.replay(*args, delay=-1)
    rows = {
        k: dict(frozen=False, metrics=dict(net_return=r, max_drawdown=0.1, trades=2))
        for k, r in (("equal", 0.05), ("ensemble", 0.051))
    }
    assert validation.compare(rows)["passed"]
    assert not validation.compare(rows, 0.002)["passed"]


def test_readonly_backup_verification(tmp_path, monkeypatch):
    import sqlite3
    import sys
    from afq import __main__ as cli

    local_env(monkeypatch, tmp_path)
    dbpath = tmp_path / "jobs.db"
    with sqlite3.connect(dbpath) as conn:
        conn.execute("CREATE TABLE jobs(id TEXT)")
    conn.close()
    before = dbpath.read_bytes()
    monkeypatch.setattr(sys, "argv", ["afq", "verify", "--run", "1" * 32])
    with pytest.raises(ValueError):
        cli.main()
    assert dbpath.read_bytes() == before


def test_invalid_benchmark_does_not_count(monkeypatch):
    def replay(*args, **kwargs):
        return {
            "metrics": {
                "trades": int(args[4] != "equal"),
                "max_drawdown": 0.1,
                "net_return": 0.1,
            },
            "frozen": False,
        }

    monkeypatch.setattr(validation, "replay", replay)
    base = {k: replay(None, None, None, None, k) for k in ("ensemble", "equal")}
    costs = validation.cost_scenarios(None, None, 1, 10, base, strategies=tuple(base))
    assert all(not x["passed"] and x["excess"] is None for x in costs.values())


def test_partition_contract_revisions_and_integrity(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    path = "/api/v1/data/partitions"
    url = path + "/XSHE/2024-06-03"
    csv = "date,symbol,open,high,low,close,volume,member,status,available_at\n"
    csv += "2024-06-03,000001,10,11,8,9,1000,1,open,2024-06-03T15:05:00+08:00\n"
    csv += "2024-06-03,000002,,,,,,1,halt,2024-06-03T15:05:00+08:00\n"
    body = dict(declared=True, source="fixture", symbols=["000001", "000002"], csv=csv)
    with TestClient(app, headers={"Authorization": "Bearer " + TOKEN}) as c:
        for delta in [
            dict(csv=csv.replace("15:05", "14:30")),
            dict(csv=csv.replace(",11,", ",7,")),
            dict(symbols=["000001"]),
            dict(csv=csv.replace(",,,,,,", ",1,,,,,")),
        ]:
            assert c.post(url, json=dict(body, **delta)).status_code == 409
        assert c.post(url, json=dict(body, declared=False)).status_code == 422
        meta = c.post(url, json=body).raise_for_status().json()
        assert meta["eligible"] == 1 and not meta["forward_eligible"]
        assert c.post(url, json=body).json() == meta
        sid = meta["snapshot"]
        body["csv"] = csv.replace(",11,", ",12,")
        assert c.post(url, json=body).status_code == 409
        assert c.post(url, json=dict(body, previous=sid)).json()["revision"] == 2
        assert len(c.get(path).json()["partitions"]) == 2
        coverage = "/api/v1/data/coverage/XSHE"
        query = dict(source="fixture", start="2024-06-03", end="2024-06-05")
        historical = (
            c.get(coverage, params=dict(query, as_of=meta["received"]))
            .raise_for_status()
            .json()
        )
        assert historical["revisions"] == {"2024-06-03": sid}
        assert historical["missing"] == ["2024-06-04", "2024-06-05"]
        latest = c.get(coverage, params=query).raise_for_status().json()
        assert latest["revisions"]["2024-06-03"] != sid and latest["eligible"] == 1
        assert (
            c.get(coverage, params=dict(query, as_of="2024-06-07")).status_code == 409
        )
        assert (
            c.post(
                url, json=dict(body, csv=csv.replace(",halt,", ",,halt,"))
            ).status_code
            == 409
        )
        assert (
            c.post(
                path + "/XSHG/2024-06-03",
                json=dict(
                    body,
                    symbols=["600000", "600001"],
                    csv=csv.replace("000001", "600000").replace("000002", "600001"),
                ),
            )
            .raise_for_status()
            .json()["revision"]
            == 1
        )
        proof = c.get(path + "/" + sid).raise_for_status().json()
        assert (
            proof["rows"][0]["symbol"] == "000001" and proof["rows"][1]["open"] is None
        )
        assert proof["manifest"] == meta
        (tmp_path / "market-data" / sid / "raw.csv").write_bytes(b"changed")
        assert c.get(path + "/" + sid).status_code == 409
