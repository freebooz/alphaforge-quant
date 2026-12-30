"""Historical protocol compatibility, governance and scheduling regressions."""
import json

import pytest

from afq import (automation, center_dashboard, center_rights, data, jobs,
                 model_quality, model_readiness, model_runtime)


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    for key in ("AFQ_DB_HOST", "AFQ_DATA_GRANTS", "AFQ_FREE_SOURCES", "AFQ_PUSH"):
        monkeypatch.delenv(key, raising=False)
    jobs.migrate()
    return tmp_path


@pytest.mark.parametrize("version", ["AFM-1.0-price-v1", "AFM-1.1-price-v2", "AFM-1.2-pit-v3"])
def test_original_metrics_only(version):
    d = dict(count=2944, hit_rate=.58, majority_accuracy=.58, mcc=0,
             predicted_up_share=1, rank_ic={"ensemble":.0169})
    report = dict(protocol=dict(version=version, horizon=20), run_id="r",
                  diagnostics=d, models=[dict(model="fold-1", diagnostics=d)])
    result = model_quality.quality(report, 20, "historical", 60, -1)
    assert result["metrics"]["auc"] is None
    assert result["metrics"]["mcc"] == 0
    assert result["metrics"]["rank_ic"] == .0169
    assert result["folds"][0]["issues"] == ["方向单一", "未超过多数类基线"]
    assert result["suggestions"] and result["window"] == 0
    for scope in ("shadow", "forward", "incremental", "paper-replay"):
        with pytest.raises(ValueError):
            model_quality.quality(report, 20, scope, 0, -1)
    with pytest.raises(ValueError):
        model_quality.quality(report, 5, "historical", 0, -1)


def test_rights_and_readiness_fail_closed(isolated, monkeypatch):
    grant = dict(expires="2099-01-01T00:00:00+00:00", evidence="secret-proof",
                 uses=["local", "retention", "training", "factor", "backtest", "validation"])
    monkeypatch.setenv("AFQ_DATA_GRANTS", json.dumps({"local":grant}))
    audit = center_dashboard.supply_checks({"enabled":True})
    assert "secret-proof" not in json.dumps(audit)
    assert not audit["repair_sources"] and audit["push_blockers"]
    result = model_readiness.check_snapshot(isolated, dict(
        snapshot="a"*20, source="SP500-data", symbols=["SPY","A","B","C"],
        rows=8400, point_in_time=True))
    assert not result["ready"] and "yahoo" in result["reasons"][0]
    assert not model_readiness.inspect_training()["ready"]


def test_plan_deadline_uses_market_close(monkeypatch):
    monkeypatch.setattr(automation, "utc", lambda: "2026-12-28T21:04:59Z")
    assert automation.market_deadline("2026-12-24") == ("2026-12-28", False)
    monkeypatch.setattr(automation, "utc", lambda: "2026-12-28T21:05:00Z")
    assert automation.market_deadline("2026-12-24") == ("2026-12-28", True)


def test_automatic_submission_not_retry_count(isolated):
    with jobs.connect() as db:
        for key in ("auto-legacy", "manual"):
            jobs.sql(db, """INSERT INTO jobs(id,job_key,created_at,updated_at,state,note,params)
                        VALUES(?,?,?,?,'done','','{}')""", (key,key,data.utc(),data.utc()))
        totals = model_runtime.efficiency(db, {})
    assert all(w["automatic"] == 1 and w["done"] == 2 for w in totals["windows"])
    assert totals["registered"] == totals["passed"] == 0


def test_domain_messages_and_expiry(isolated):
    from afq import runtime_events

    view = dict(centers=[], activity=[], trend_bucket=1, collection={}, scheduler=None)
    with jobs.connect() as db:
        initial = runtime_events.kpi_messages(db, view, 120)
        core = {"data", "training", "factor", "strategy", "profit", "backtest", "simulation", "evolution"}
        specialized = {"model_readiness", "model_summary", "model_quality"}
        assert core | specialized <= set(initial)
        assert runtime_events.kpi_messages(db, dict(view, observed="later"), 121) == initial
        changed = runtime_events.kpi_messages(db, dict(view, collection={"retry":1}), 121)
        assert {k for k in initial if initial[k] != changed[k]} == {"data"}
        expired = runtime_events.kpi_messages(db, view, 151)
        assert all(initial[k] != expired[k] for k in core)
        assert all(initial[k] == expired[k] for k in specialized)
        later = runtime_events.kpi_messages(db, view, 421)
        assert all(initial[k] != later[k] for k in specialized)


def test_readiness_excludes_unseen_holdout():
    from .test_model_v5 import synthetic

    bars = data.validate(synthetic().assign(member=True))
    sample = model_readiness.training_sample(bars)
    assert sample["labeled"] > 0 and not sample["missing"]
    assert sample["through"] < sample["first_test"]
    bars.loc[bars.date >= sample["first_test"], "close"] *= 2
    assert model_readiness.training_sample(bars) == sample


def test_pending_sessions_reconcile_receipts_and_holidays(isolated, monkeypatch):
    from afq import runtime_events

    cfg = {"source": "AFQ-LocalDaily", "day": "2026-12-24", "snapshot": "base"}
    stamp = "2026-12-28T21:06:00Z"
    monkeypatch.setattr(automation, "utc", lambda: "2026-12-28T21:04:59Z")
    assert automation.market_backlog(cfg)["pending"] == 0
    monkeypatch.setattr(automation, "utc", lambda: stamp)
    block = automation.market_backlog(cfg)
    assert block["pending"] == block["missing_days"] == 1
    assert block["first_missing"] == block["next_day"] == "2026-12-28"
    assert block["repair_blockers"]
    view = dict(centers=[], activity=[], trend_bucket=1, collection={}, scheduler=None)
    stream = "XNYS:D1:AFQ-LocalDaily"
    checksum = data.digest(b"payload")
    with jobs.connect() as db:
        before = runtime_events.kpi_messages(db, view, 120)
        jobs.sql(db, "INSERT INTO feed_candidates VALUES(?,?,?,?,?,?,?,?)",
                 (stream, "2026-12-28", "archive", cfg["source"], stamp, checksum, "payload", "{}"))
        after = runtime_events.kpi_messages(db, view, 120)
        assert {k for k in before if before[k] != after[k]} == {"training", "model_summary", "model_readiness"}
    waiting = automation.market_backlog(cfg)
    assert not waiting["missing"] and waiting["state"] == "等待及时行情窗口结束"
    monkeypatch.setattr(automation, "utc", lambda: "2026-12-29T21:05:00Z")
    with jobs.connect() as db:
        jobs.sql(db, "INSERT INTO feed_candidates VALUES(?,?,?,?,?,?,?,?)",
                 (stream, "2026-12-28", "timely", cfg["source"], stamp, checksum, "payload", None))
    pending = automation.market_backlog(cfg)
    assert pending["pending"] == 2 and pending["received_days"] == 1
    assert pending["first_missing"] == "2026-12-29" and not pending["missing"]
    assert pending["state"] == "已收到待处理"
    with jobs.connect() as db:
        jobs.sql(db, "INSERT INTO feed_choices VALUES(?,?,?,?,?,?)",
                 (stream, "2026-12-28", "timely", checksum, "base", stamp))
    assert automation.market_backlog(cfg)["state"] == "已锁定待推进"
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE feed_candidates SET payload='changed' WHERE lane='timely'")
    assert automation.market_backlog(cfg)["state"] == "证据冲突"


def test_specific_source_preflight_and_worker_budget(isolated, monkeypatch):
    grant = dict(expires="2099-01-01T00:00:00+00:00", evidence="private-ref",
                 uses=["local", "retention", "training", "factor", "validation"])
    monkeypatch.setenv("AFQ_DATA_GRANTS", json.dumps({"lean": grant}))
    restrictions = model_readiness.input_restrictions()
    assert restrictions["lean_legacy"] is None
    assert "backtest" in restrictions["lean_v5"]
    assert restrictions["archive_v5"] and "private-ref" not in str(restrictions)
    current = model_runtime.live()
    current["device"].update(min_free_mb=512, free_bytes=511 * 1048576)
    monkeypatch.setattr(model_runtime, "live", lambda: current)
    assert any("磁盘余量不足" in issue for issue in model_readiness.inspect_training()["blockers"])


def test_training_disk_requires_native_measurement(isolated, monkeypatch):
    monkeypatch.setattr(model_readiness.native_resources, "free_bytes", lambda root: None)
    missing = model_readiness.inspect_training()
    assert missing["disk_mb"] is None and not missing["ready"]
    assert any("无法核验训练数据目录磁盘余量" in p for p in missing["blockers"])
    monkeypatch.setattr(model_readiness.native_resources, "free_bytes", lambda root: 11 * 1048576 + 1)
    limited = model_readiness.inspect_training()
    assert limited["disk_mb"] == 11 and not limited["ready"]
    assert any("磁盘余量不足" in p for p in limited["blockers"])


def test_gap_causes_exclude_unconfirmed_membership_and_do_not_overlap():
    import pandas as pd
    from afq.center_governance import gap_causes
    days = ["2026-12-23", "2026-12-24", "2026-12-28"]
    frame = pd.DataFrame(dict(expected=[5, 5, None], records=[3, 5, None],
                              observed=[2, 5, None], ohlcv=[1, 2, None]), index=days)
    result = gap_causes(frame)
    assert result["absent"]["records"] == 2 and result["unpriced"]["records"] == 1
    assert result["incomplete"] == dict(records=4, days=2, first=days[0], last=days[1])
    assert sum(c["records"] for c in result.values()) == 7
    frame.loc[days[0], "records"] = 7
    assert gap_causes(frame) is None
    assert gap_causes(frame.iloc[2:]) is None
