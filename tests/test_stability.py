"""Dynamic GPU challenger. Tests run without real-market files or trading access."""

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from afq import stability as study, stability_view as view, data


def test_boundaries_have_embargo_and_nonoverlap():
    for decision in (750, 2000, 2252, 2504, 2756):
        train, cal = study.indices(decision)
        assert (np.diff(train) == 20).all()
        assert train[-1] + 20 + 5 < cal[0]
        assert len(cal) == 126 and cal[-1] + 20 + 5 < decision
    with pytest.raises(ValueError):
        study.indices(220)


def test_probabilities_and_balanced_rule_are_separate():
    edge = study.SPEC["band_bp"] / 10000
    y = np.array([-edge - 0.001, -edge, -0.0001, 0, 0.00001, edge, 0.01])
    np.testing.assert_array_equal(study.buckets(y), [0, 1, 1, 1, 2, 2, 3])
    with pytest.raises(ValueError):
        study.buckets(np.array([np.nan]))
    p = np.array([[0.41, 0.04, 0.05, 0.50]])
    prev = p.copy()
    plain, weighted = study.classify(p, [0.48, 0.01, 0.01, 0.50])
    assert plain.item() == 2 and weighted.item() == 1
    np.testing.assert_array_equal(p, prev)
    np.testing.assert_allclose(study.three(p).sum(1), 1)
    assert not study.temperature(np.ones((20, 4)), np.zeros(20, dtype=int))["fitted"]


def test_inference_ignores_future_missingness_and_post_decision_members():
    rng = np.random.default_rng(30)
    data_ = SimpleNamespace(x=rng.normal(size=(50, 5, 8)).astype("float32"))
    mask = np.ones((50, 5), bool)
    mask[:30, 2] = False
    features = study.features(data_, mask)
    positions = study.rows(mask, np.arange(30, 35))
    assert len(positions[0]) == 25
    labels = np.ones((50, 5))
    labels[31, 2] = np.nan
    assert len(study.rows(mask, np.arange(30, 35), labels)[0]) == 24
    assert len(study.rows(mask, np.arange(30, 35))[0]) == 25
    means = np.zeros(features.shape[-1])
    scales = np.ones_like(means)
    before = study.sequences(features, positions, means, scales)
    data_.x[35:] = 1e8
    mask[35:] = False
    after = study.sequences(study.features(data_, mask), positions, means, scales)
    np.testing.assert_array_equal(before, after)
    assert (after[2, :-1] == 0).all() and after[2, -1, -1] == 1


def test_unverified_or_changed_study_is_not_served(tmp_path, monkeypatch):
    folder = tmp_path / "stability"
    folder.mkdir()
    monkeypatch.setenv("AFQ_STABILITY_DIR", str(folder))
    assert view.summary() == {"available": False}
    results = folder / "fold-1"
    results.mkdir()
    path = results / "predictions.parquet"
    pd.DataFrame(
        dict(
            date=pd.to_datetime(["2020-01-02"] * 2),
            symbol=["Z", "A"],
            mean_return=[0.1, 0.1],
            observed=[np.nan, 0.001],
        )
    ).to_parquet(path, index=False)
    report = {
        "protocol": {"spec": study.SPEC},
        "admitted": False,
        "live_trading": False,
        "folds": [dict(first_test="2020-01-02", last_test="2020-01-02")] * 4,
        "phases": {
            "backtest": dict(
                mature=1,
                pending=1,
                missing=0,
                predicted=2,
                methods={key: {} for key in [*study.METHODS, "equal"]},
            )
        },
    }
    data.save(folder / "report.json", report)
    data.save(folder / "checksums.json", study.inventory(folder))
    proof = dict(
        approval=False,
        independent_process=True,
        protocol=study.SPEC["version"],
        report_sha256=study.checksum(folder / "report.json"),
        index_sha256=study.checksum(folder / "checksums.json"),
    )
    data.save(folder.with_suffix(".verified.json"), proof)
    rows = view.batch()["rows"]
    assert [r["symbol"] for r in rows] == ["A", "Z"] and rows[1]["observed"] is None
    with pytest.raises(ValueError):
        view.batch("2019-09-01")
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="校验"):
        view.batch()
    data.save(folder / "report.json", dict(report, admitted=True))
    with pytest.raises(ValueError, match="凭据"):
        view.read()


def test_protected_period_blocks_training_and_verification(tmp_path, monkeypatch):
    monkeypatch.setattr(study.trials, "protected", lambda *_: True)
    monkeypatch.setattr(study.torch.cuda, "is_available", lambda: True)
    monkeypatch.setenv("AFQ_TRAIN_DEVICE", "cuda")
    for call in (study.prepare, study.research):
        with pytest.raises(ValueError, match="保护"):
            call(tmp_path, tmp_path / "forbidden")
    assert not (tmp_path / "forbidden").exists()


def test_network_is_causal_and_all_outputs_trainable():
    study.torch.set_num_threads(2)
    net = study.Temporal().eval()
    shape = (3, study.SPEC["window"], len(study.SPEC["features"]))
    batch = study.torch.randn(shape)
    output = net(batch)
    assert output.shape == (3, 5) and study.torch.isfinite(output).all()
    states = net.body(batch.transpose(1, 2))[:, :, :12]
    batch[:, 12:] = 123.0
    assert study.torch.equal(states, net.body(batch.transpose(1, 2))[:, :, :12])


def test_monitor_rollback_never_activates_rejected_or_moves_cash(tmp_path, monkeypatch):
    from afq import jobs, forward, recovery
    from .test_pipeline import local_env

    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    cfg = {"axis": ["AAA", "SPY"], "paper_monitor": "new"}
    meta = {"snapshot": "S", "end": "2025-10-03"}
    versions = {
        "new": "paper",
        "rejected": "rejected",
        "shadow": "shadow",
        "old": "paper",
        "stale": "paper",
    }
    with jobs.connect() as db:
        for name, stage in versions.items():
            state = {
                "snapshot": "S" if name != "stale" else "T",
                "day": meta["end"],
                "axis": cfg["axis"],
                "ledger": {
                    "cash": 1000,
                    "frozen_reason": "回撤" if name == "new" else "",
                },
            }
            jobs.sql(
                db,
                "INSERT INTO model_registry VALUES(?,?,?,?)",
                (name, stage, 1, "test"),
            )
            jobs.sql(
                db,
                "INSERT INTO paper_accounts VALUES(?,?,?)",
                (name, 1, forward.encode(state)),
            )
    before = [forward.account(k) for k in versions]
    assert recovery.pick(cfg, list(versions), meta) == "old"
    assert cfg["last_recovery"]["reason"] == "回撤" and not cfg["paper_monitor_stopped"]
    assert before == [forward.account(k) for k in versions]
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE model_registry SET state='quarantined' WHERE run_id='old'")
    assert recovery.pick(cfg, ["rejected", "shadow", "stale"], meta) is None
    assert cfg["last_recovery"]["source"] == "old" and cfg["paper_monitor_stopped"]
    assert recovery.pick(cfg, ["rejected", "shadow"], meta) is None


def test_monitor_respects_emergency_and_profit_stop(tmp_path, monkeypatch):
    from afq import jobs, forward, recovery
    from .test_pipeline import local_env

    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    cfg = {"axis": ["AAA", "SPY"], "paper_monitor": "a"}
    meta = {"snapshot": "S", "end": "2025-10-03"}
    with jobs.connect() as db:
        for name in ("a", "b"):
            state = {
                "snapshot": "S",
                "day": meta["end"],
                "axis": cfg["axis"],
                "ledger": {"frozen_reason": ""},
            }
            jobs.sql(
                db,
                "INSERT INTO model_registry VALUES(?,?,?,?)",
                (name, "paper", 1, "test"),
            )
            jobs.sql(
                db,
                "INSERT INTO paper_accounts VALUES(?,?,?)",
                (name, 1, forward.encode(state)),
            )
        jobs.sql(db, "UPDATE paper_stop SET frozen=1")
    assert recovery.pick(cfg, ["a", "b"], meta) is None
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE paper_stop SET frozen=0")
    monkeypatch.setattr(
        recovery.profit_watch,
        "current",
        lambda db, r: "SUSPENDED" if r == "a" else None,
    )
    assert recovery.pick(cfg, ["a", "b"], meta) == "b"
