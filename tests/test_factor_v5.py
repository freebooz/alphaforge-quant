import json
import numpy as np
import pandas as pd
import pytest
from afq import (
    data,
    factor_forward as forward,
    factor_jobs as queue,
    factor_study as study,
    jobs,
    outcomes,
)
from afq.factor_api import Plan, result
from afq.factor_engine import Engine, HORIZONS, inputs, parse, presets
from .test_pipeline import fixture, local_env


def source(monkeypatch, tmp_path, n=1100):
    local_env(monkeypatch, tmp_path)
    monkeypatch.setenv(
        "AFQ_DATA_GRANTS",
        json.dumps(
            {
                "local": dict(
                    uses=["local", "retention", *queue.PURPOSES],
                    evidence="test-only",
                    expires="2099-01-01T00:00:00Z",
                )
            }
        ),
    )
    jobs.migrate()
    path = tmp_path / "daily.parquet"
    fixture(n).assign(member=True).to_parquet(path, index=False)
    return data.snapshot(tmp_path, path)[1]


def test_live_denial_and_retry(monkeypatch, tmp_path):
    meta = source(monkeypatch, tmp_path)
    sid = meta["snapshot"]
    cfg = Plan(snapshot=sid).checked()
    with jobs.connect() as db:
        jid = queue.submit(db, cfg)
        jobs.sql(db, "UPDATE factor_policy SET enabled=1,config=?", (json.dumps(cfg),))
    file = tmp_path / "snapshots" / sid / "manifest.json"
    data.save(file, dict(meta, source="SP500-data · 归档"))
    with pytest.raises(ValueError, match="授权"):
        study.open_panel(sid)
    assert queue.process()
    assert result(jid)["state"] == "failed" and "授权" in result(jid)["note"]
    with jobs.connect() as db:
        with pytest.raises(ValueError, match="授权"):
            queue.submit(db, cfg)
        data.save(file, meta)
        queue.schedule(db)
    assert queue.claim()[0] != jid


def test_e2e_rejections_and_monitor(monkeypatch, tmp_path):
    meta = source(monkeypatch, tmp_path)
    sid = meta["snapshot"]
    defs = [dict(x, enabled=True) for x in presets()[:8]]
    monkeypatch.setattr(queue, "catalog", lambda db: defs)
    cfg = Plan(
        snapshot=sid, population=1, generations=1, manual={d["id"]: 1 for d in defs[:3]}
    ).checked()
    with jobs.connect() as db:
        jid = queue.submit(db, cfg)
    assert queue.process()
    response = result(jid)
    assert response["state"] == "done", response
    report = response["report"]
    assert report["passed"] == 0 and "results" not in report["combo"]
    assert report["audit"]["train_last_label"] < report["validation_start"]
    assert report["audit"]["screen_last_label"] < report["audit_start"]
    assert report["prospective"]["state"] == "BLOCKED"
    assert report["audit"]["pending_labels"] == 60
    for item in report["definitions"]:
        assert set(map(int, item["decay"])) == set(HORIZONS)
        assert set(map(int, item["monitor"])) == {20, 60, 120, 250}
        assert item["audit"]["last_origin"] < meta["end"]
        assert item["lifecycle"] == "REJECTED" and not item["audit"]["eligible"]
    file = next((queue.output(jid) / "checks").glob("*.json"))
    old = data.load(file)
    assert study.checkpoint(file, old["key"])
    assert not study.checkpoint(file, "other")
    old["row"]["veto"] = []
    data.save(file, old)
    assert not study.checkpoint(file, old["key"])


def test_retrained_ablation_and_matrix_integrity(tmp_path, monkeypatch):
    n = 500
    panel = data.features(data.validate(fixture(n).assign(member=True)))[0]
    active = np.ones((n, 3), bool)
    rng = np.random.default_rng(15)
    xs = rng.normal(size=(3, n, 3))
    y = xs[0] * 0.15 + rng.normal(size=(n, 3)) * 0.01
    items = [
        dict(id=str(i), name=str(i), direction=1, category=str(i), veto=[])
        for i in range(3)
    ]
    items.append(dict(veto=["未通过"]))
    original = outcomes.ridge
    widths = []

    def observe(x, *a):
        widths.append(x.shape[1])
        return original(x, *a)

    monkeypatch.setattr(outcomes, "ridge", observe)
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    folder = queue.output("demo")
    combo = study.mixture(
        items,
        lambda r: xs[int(r["id"])],
        active,
        y,
        panel,
        360,
        5,
        dict(manual={}),
        folder,
        lambda note: None,
    )
    assert widths.count(3) == 3 * widths.count(4) > 0
    assert combo["contribution"]["0"]["mse_change"] > 0
    assert all(k["last_label"] < k["date"] for k in combo["history"])
    assert "gross_return" in combo["results"]["ai"]
    body = queue.encode(dict(combo=combo, protocol=queue.PROTOCOL)).encode()
    seal = data.digest(body)
    data.atomic(folder / (seal + ".json"), body)
    assert queue.read_report("demo", seal)
    (folder / "labels.parquet").write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="labels"):
        queue.read_report("demo", seal)


def test_masked_operators_and_group_entry():
    bars = data.validate(fixture(350))
    panel = data.features(bars)[0]
    active = np.ones((350, 3), bool)
    active[6, 1] = False
    engine = Engine(inputs(panel, active), active)
    for name in ("minmax", "iqr", "madclip"):
        assert np.isnan(engine.compute(parse(name + "(tr)")).iat[6, 1])
    assert engine.compute(parse("corr(ret*0,ret,20)")).isna().all().all()
    y = outcomes.horizon_targets(panel, active, HORIZONS)[250]["return"]
    assert y[0, 0] == pytest.approx(
        panel["close"].iat[250, 0] / panel["open"].iat[1, 0] - 1
    )
    assert np.isnan(y[-250:]).all()
    x = np.tile(np.arange(1, 6), (10, 1))
    values = x / 100
    values[1, 0] = np.nan
    _, detail = study.group_analysis(x, values, 2)
    assert detail["dates"] == 9 and detail["periods"] == 5
    assert detail["cumulative"][0] == pytest.approx(1.01**5 - 1)
    assert not detail["short_executable"]


def test_forward_boundary_and_reconciliation(tmp_path, monkeypatch):
    from afq import feeds
    from .test_automation import batch

    meta = source(monkeypatch, tmp_path, 301)
    meta.update(received_verified=True, forward_eligible=True)
    data.save(tmp_path / "snapshots" / meta["snapshot"] / "manifest.json", meta)
    assert forward.verified_bars(meta) is None
    bars = fixture(310).assign(member=True)
    cal = data.sessions(bars.date.min(), bars.date.max()).iloc[301:]

    def move(i):
        now = (cal.close.iloc[i] + pd.Timedelta(minutes=6)).isoformat()
        for module in (data, feeds, forward):
            monkeypatch.setattr(module, "utc", lambda: now)

    def append(head, i):
        move(i)
        cfg = dict(source="local", snapshot=head["snapshot"], day=head["end"])
        with jobs.connect() as db:
            jobs.sql(
                db,
                """INSERT INTO automation VALUES(1,1,0,NULL,0,?,?,?)
                ON CONFLICT(id) DO UPDATE SET body=excluded.body""",
                (json.dumps(cfg), data.utc(), "test"),
            )
        day, raw = batch(cal, bars, i)
        feeds.publish(raw, day, "local")
        return feeds.next_batch(cfg)

    meta = append(meta, 0)
    assert forward.verified_bars(meta) is not None

    def prepare():
        return forward.prepare(
            meta,
            [dict(veto=[], alerts=[], id="x", direction=1)],
            lambda r: np.array([[1, 2, 3]]),
            3,
            np.ones(3, bool),
        )

    with monkeypatch.context() as context:
        context.delenv("AFQ_DATA_GRANTS", raising=False)
        assert prepare()["state"] == "BLOCKED"
    item = prepare()
    assert item["entry"] == str(cal.index[1].date()) and item["maturity"] == str(
        cal.index[3].date()
    )
    report = dict(meta=meta, prospective=item)
    body = queue.encode(report).encode()
    seal = data.digest(body)
    for jid in ("a", "b"):
        data.atomic(queue.output(jid) / (seal + ".json"), body)
    with jobs.connect() as db:
        jobs.sql(
            db,
            """INSERT INTO factor_studies(id,created,changed,state,sid,config,note,seal)
                VALUES(?,?,?,'done',?,'{}','',?)""",
            ("a", data.utc(), data.utc(), meta["snapshot"], seal),
        )
        forward.record(db, "a", seal, report)
        with pytest.raises(ValueError, match="重复登记"):
            forward.record(db, "b", seal, report)
        assert len(forward.ledger(db)) == 1
        monkeypatch.setattr(forward, "utc", lambda: cal.open.iloc[1].isoformat())
        with pytest.raises(ValueError, match="事后"):
            forward.record(db, "b", seal, report)
    child = meta
    for i in (1, 2, 3):
        child = append(child, i)
    with jobs.connect() as db:
        # The middle receipt is required even when both endpoints are valid.
        day = str(cal.index[2].date())
        db.execute("SAVEPOINT corrupt")
        db.execute("UPDATE feed_candidates SET payload='modified' WHERE day=?", (day,))
        forward.reconcile(db, child)
        assert not forward.ledger(db)[0]["result"]
        db.execute("ROLLBACK TO corrupt")
        db.execute(
            "UPDATE feed_choices SET chosen_at=? WHERE day=?",
            (cal.open.iloc[3].isoformat(), day),
        )
        forward.reconcile(db, child)
        assert not forward.ledger(db)[0]["result"]
        db.execute("ROLLBACK TO corrupt")
        db.execute("UPDATE feed_choices SET lane='archive' WHERE day=?", (day,))
        forward.reconcile(db, child)
        assert not forward.ledger(db)[0]["result"]
        db.execute("ROLLBACK TO corrupt")
        db.execute("RELEASE corrupt")
        move(2)
        forward.reconcile(db, child)
        assert not forward.ledger(db)[0]["result"]
        move(3)
        db.execute(
            "UPDATE automation SET body=?",
            (
                json.dumps(
                    dict(snapshot=child["snapshot"], day=child["end"], source="local")
                ),
            ),
        )
        queue.settle_due(db)
        queue.settle_due(db)
        settled = forward.ledger(db)
        assert len(settled) == 1
        assert len(settled[0]["result"]["receipts"]) == 4
        assert settled[0]["result"]["formal"] is False
        db.execute("UPDATE factor_forecasts SET seal='changed'")
        with pytest.raises(ValueError, match="封签"):
            forward.ledger(db)


def test_history_is_truncated_and_source_checked(tmp_path, monkeypatch):
    folder = tmp_path / "history"
    frame = pd.DataFrame(
        dict(
            date=pd.date_range("2015-01-01", periods=330).strftime("%Y-%m-%d"),
            close=np.arange(330) + 100.0,
            source="Cboe SPX",
        )
    )
    body = frame.to_csv(index=False).encode()
    data.atomic(folder / "v1" / "SPX.csv", body)
    data.save(
        folder / "latest.json",
        dict(snapshot="v1", checksums={"SPX.csv": data.digest(body)}),
    )
    monkeypatch.delenv("AFQ_DATA_GRANTS", raising=False)
    end = frame.date.iloc[300]
    assert study.market_history(tmp_path, end) is None
    monkeypatch.setenv(
        "AFQ_DATA_GRANTS",
        json.dumps(
            {
                "cboe": dict(
                    uses=["local", "retention", "factor", "validation"],
                    evidence="test",
                    expires="2099-01-01T00:00:00+00:00",
                )
            }
        ),
    )
    result = study.market_history(tmp_path, end)
    assert result["n"] == 301 and result["end"] == end and result["observations"] == 31


def test_recheck_before_publish(monkeypatch, tmp_path):
    meta = source(monkeypatch, tmp_path, 50)
    sid = meta["snapshot"]
    with jobs.connect() as db:
        jid = queue.submit(db, Plan(snapshot=sid).checked())

    def alter_manifest(cfg, path, check):
        data.save(
            tmp_path / "snapshots" / sid / "manifest.json", dict(meta, end="2030-01-01")
        )
        return dict(meta=meta)

    monkeypatch.setattr(study, "run", alter_manifest)
    assert queue.process()
    assert result(jid)["state"] == "failed" and "变化" in result(jid)["note"]
