"""All prices, credentials and timestamps here are isolated test inputs."""

import json
import sqlite3
import numpy as np
import pandas as pd
import pytest

from afq import backtest_data as history, backtest_jobs as queue, center_rights
from afq import data, dynamic_data, jobs, trials, validation_center as center
from afq import validation_protocol as protocol, validation_shadow as shadow
from afq.independent_ledger import verify_report
from afq.strategy_rules import encode
from tests.test_pipeline import local_env, fixture


def synthetic_history():
    p = data.features(fixture(450))[0]
    shape = p["close"].shape
    raw = dynamic_data.Panel(
        p["close"].index,
        list(p["close"].columns),
        np.ones(shape, bool),
        np.ones(shape, bool),
        np.zeros(shape, bool),
        *(
            p[k].to_numpy()
            for k in ("open", "close", "high", "low", "volume", "split", "dividend")
        ),
    )
    return history.features(raw), history.Config(
        train=126, test=21, strategies=["ai", "equal", "ma"], paths=100, stress=[]
    )


def test_prefix_refit_detects_changed_decision():
    t, c = synthetic_history()
    a = history.universe(t, c)
    _, pred = history.forecast(t, c, a, 300, 450)
    targets = queue.signals(t, c, a, pred, 300, 450)
    t.y[400:] = 1234
    assert history.causal_check(t, c, 300, 450, targets)["passed"]
    targets[300] = {}
    with pytest.raises(ValueError, match="截断未来"):
        history.causal_check(t, c, 300, 450, targets)


def test_audit_job_restart_and_weekly_review(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    t, c = synthetic_history()
    meta = tmp_path / "history" / "synthetic"
    meta.mkdir(parents=True)
    index = meta / "SPX.csv"
    pd.DataFrame({"date": t.days, "close": t.p.close[:, -1]}).to_csv(index, index=False)
    (meta / "manifest.json").write_text(
        encode({"checksums": {"SPX.csv": queue.checksum(index)}})
    )
    plan = dict(
        available=[t.days[300], t.days[-1]],
        dataset="synthetic",
        first_ohlcv=t.days[0],
        lookback=1200,
        calendar="test",
        code=queue.code_id(),
        native=hasattr(queue.NATIVE, "historical_match"),
        environment=protocol.environment(),
        experiments=len(c.strategies),
        incomplete_days=0,
    )
    monkeypatch.setattr(queue, "pin", lambda c: plan)
    monkeypatch.setattr(queue, "prepare", lambda *args: t)

    def synthetic_only(plan, c):
        assert plan["dataset"] == "synthetic"

    monkeypatch.setattr(center_rights, "historical", synthetic_only)
    run = queue.submit(c)
    row, _ = queue.claim()
    assert run == row["id"]
    points = {}
    report = queue.compute(row, points, lambda *args: None)
    assert report["causality"]["passed"]
    assert encode(queue.compute(row, points, lambda *args: None)) == encode(report)
    result = verify_report(report, queue.get)
    assert result["fills"] and result["folds"] > 1 and not result["paper_allowed"]
    with jobs.connect() as db:
        jobs.sql(
            db,
            "INSERT INTO historical_evidence VALUES(?,?,?,?,?)",
            (run, row["fingerprint"], queue.put(report), data.utc(), ""),
        )
    assert center.weekly() and not center.weekly()
    with jobs.connect() as db:
        assert center.historical_review(db)["events"] == result["events"]
    report["folds"][0]["test"][1] = report["days"][-1]
    with pytest.raises(ValueError, match="预测与回测"):
        verify_report(report, queue.get)


def test_252_separate_daily_books_and_locked_receipts(tmp_path, monkeypatch):
    from afq import forward, policy, supervision
    from afq.models import Forecast

    local_env(monkeypatch, tmp_path)
    monkeypatch.setenv("AFQ_VALIDATION_MIN_EXCESS_BP", "25")
    jobs.migrate()
    raw = fixture(430)
    raw["open"] = raw["close"] = 100.0
    raw["high"], raw["low"] = 101.0, 99.0
    panel, names, _, y = data.features(raw)
    dates = panel["close"].index
    axis = list(panel["close"].columns)
    run = "a" * 32
    before = str(dates[-253].date())
    cal = data.sessions(dates[-252], dates[-1] + pd.Timedelta(days=14))
    entry = dict(version=2, state="shadow", reason="")
    report = {
        "protocol": {
            "axis": axis,
            "execution_checks": True,
            "annual_cost_usd": 1,
            "trial": {"spec": {"independent_validation": protocol.specification()}},
        },
        "snapshot": {"snapshot": "synthetic"},
    }
    days, forecasts = [], {}
    with jobs.connect() as db:
        jobs.sql(db, "INSERT INTO run_seals VALUES(?,?,?)", (run, "b" * 64, data.utc()))
        jobs.sql(
            db, "INSERT INTO model_registry VALUES(?,?,?,?)", (run, "shadow", 2, "")
        )
        trials.reserve(
            db,
            run,
            before,
            before + "T17:00:00Z",
            binding=protocol.binding(db, run, 2, report),
        )
        assert not protocol.shadow_error(db, run, 2)
        assert protocol.admission_error(db, run, 3)
        for i, d in enumerate(dates[-252:]):
            day = str(d.date())
            stamp = (cal.close.iloc[i] + pd.Timedelta(minutes=10)).isoformat()
            sid = f"synthetic{i}"
            days.append((day, sid, stamp))
            forecasts[day] = [
                dict(
                    id=f"{run}-{day}-{s}-forward",
                    decision=day,
                    snapshot=sid,
                    symbol=s,
                    recorded_at=stamp,
                    as_of=cal.close.iloc[i].isoformat(),
                    expires_at=cal.open.iloc[i + 1].isoformat(),
                    model="fold-4",
                    eligible=True,
                    lightgbm=0.4 + 0.1 * j,
                    tcn=0.4 + 0.1 * j,
                    probability=0.4 + 0.1 * j,
                    ensemble=float(j),
                    expected_return=0.01,
                    q10=-0.05,
                    environment="shadow",
                )
                for j, s in enumerate(axis[:-1])
            ]
            today = dict(
                day=day,
                recorded_at=stamp,
                timely=True,
                reconciled=True,
                qualified=True,
                prospective=True,
                model_version=2,
                model_state="shadow",
                risk_epoch=0,
                positions=[0] * len(axis),
                nav_cents=policy.CAPITAL,
                cash_cents=policy.CAPITAL,
                receivable_cents=0,
                due=str(cal.index[i + 1].date()),
            )
            prefix = {k: v.loc[:d] for k, v in panel.items()}
            jobs.sql(
                db,
                "INSERT INTO paper_days VALUES(?,?,?,?)",
                (run, day, sid, encode(today)),
            )
            if not i:
                for invalid in (
                    dict(timely=False),
                    dict(archive=True),
                    dict(reconciled=False),
                ):
                    with pytest.raises(ValueError):
                        shadow.append(
                            db,
                            run,
                            report,
                            entry,
                            prefix,
                            forecasts[day],
                            today | invalid,
                            1,
                        )
            shadow.append(db, run, report, entry, prefix, forecasts[day], today, i + 1)
            forward.insert_predictions(db, run, forecasts[day])
            forward.mature(
                db, run, dates[: len(dates) - 252 + i + 1], axis, y, sid, stamp
            )
        state = dict(
            day=day,
            snapshot=sid,
            axis=axis,
            peak=policy.CAPITAL,
            nav=policy.CAPITAL,
            ledger=forward.Ledger(policy.CAPITAL, len(axis)).dump(),
            pending=None,
            qualified_days=252,
        )
        jobs.sql(
            db, "INSERT INTO paper_accounts VALUES(?,?,?)", (run, 252, encode(state))
        )
        reviews = jobs.sql(
            db, "SELECT body FROM validation_reviews ORDER BY day"
        ).fetchall()
        assert [json.loads(r["body"])["sessions"] for r in reviews] == [30, 90, 252]
    plan = trials.plan(run)
    from afq import signals, paper_api

    assert paper_api.days(run) == []
    assert not signals.latest(run)["signals"]
    assert paper_api.forward_review(run) == dict(
        sealed=False,
        passed=False,
        qualified=252,
        required=252,
        reason="终检未封存，仅显示观察进度",
    )
    result = shadow.verify(run, report, panel, days, forecasts, plan)
    assert result["sessions"] == 252 and result["ensemble"]["trades"] > 0
    assert result["ensemble"] == result["equal"] and not result["passed"]
    assert result["after_operations"] < result["ensemble"]["net_return"] < 0
    assert not shadow.verify(run, report, panel, days[:-1], forecasts, plan)["passed"]

    class FrozenModel:
        def predict(self, x, indices, columns):
            assert (
                list(indices) == list(range(len(dates) - 252, len(dates)))
                and columns == names
            )
            return {
                k: np.array([[p[k] for p in forecasts[d]] for d, _, _ in days])
                for k in (
                    "probability",
                    "ensemble",
                    "expected_return",
                    "q10",
                    "lightgbm",
                    "tcn",
                )
            }

    monkeypatch.setattr(Forecast, "reload", lambda *args: FrozenModel())
    monkeypatch.setattr(supervision, "reopen", lambda root, sid: (raw, {}))
    supervision.finalize(run, report)
    supervision.finalize(run, report)
    with jobs.connect() as db:
        rows = jobs.sql(
            db, "SELECT evidence FROM forward_verdicts WHERE run_id=?", (run,)
        ).fetchall()
        assert len(rows) == 1
        verdict = json.loads(rows[0]["evidence"])
        assert verdict["qualified"] == 252 and not verdict["passed"]
        assert verdict["diagnostics"]["count"] == (252 - data.HORIZON) * (len(axis) - 1)
        assert verdict["forward_execution"]["head"] == result["head"]
        from afq import validation_kpis

        dashboard = validation_kpis.snapshot(db, "forward", run, "", "", 0, 30)
        assert dashboard["selected"]["sealed"] is False
        assert dashboard["summary"]["approved"] == 0
        released = dashboard["detail"]
        assert len(released["curve"]) == 251
        assert released["lower"] == pytest.approx(
            result["interval"]["low"] - 100 / policy.CAPITAL
        )
        assert released["metrics"]["economic_net"] == result["after_operations"]
        partial = validation_kpis.snapshot(db, "forward", run, "", "", 60, 30)
        assert "lower" not in partial["detail"]
        assert "economic_net" not in partial["detail"]["metrics"]
        assert protocol.admission_error(db, run, 3)
        assert protocol.shadow_error(db, run, 2)
    forecasts[days[3][0]][0]["ensemble"] += 0.1
    with pytest.raises(ValueError, match="封存不符"):
        shadow.verify(run, report, panel, days, forecasts, plan)
    with pytest.raises(sqlite3.IntegrityError), jobs.connect() as db:
        jobs.sql(db, "UPDATE validation_shadow SET body='{}' WHERE run_id=?", (run,))


def test_approval_checks_version_stop_capital_and_expiry(tmp_path, monkeypatch):
    monkeypatch.setenv("AFQ_VALIDATION_MIN_EXCESS_BP", "25")
    from tests.validation_fixture import sealed_approval
    from afq import policy

    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    run = "2" * 32
    axis = ["FIXA", "FIXB", "FIXC", "SPY"]
    account = dict(
        id="one",
        watch=axis,
        initial=policy.CAPITAL,
        capital=policy.CAPITAL,
        fee=policy.FEE,
        slip=policy.COST_BP,
        lag=1,
        strategy="ensemble",
    )
    with jobs.connect() as db:
        sealed_approval(db, run, 3, axis, stamp="2025-01-01T22:00:00+00:00")
        monkeypatch.setattr(protocol, "utc", lambda: "2025-01-02T22:00:00+00:00")
        assert not protocol.admission_error(db, run, 3, account=account)
        for value in ("", "5", "0", "-10"):
            monkeypatch.setenv("AFQ_VALIDATION_MIN_EXCESS_BP", value)
            assert protocol.admission_error(db, run, 3, account=account)
        monkeypatch.setenv("AFQ_VALIDATION_MIN_EXCESS_BP", "25")
        assert protocol.admission_error(db, run, 4)
        for mismatch in (
            dict(capital=policy.CAPITAL + 1),
            dict(initial=policy.CAPITAL + 1),
            dict(watch=axis[::-1]),
            dict(fee=0),
            dict(slip=0),
            dict(lag=0),
            dict(strategy="cash"),
        ):
            assert protocol.admission_error(db, run, 3, account=account | mismatch)
        jobs.sql(
            db,
            "INSERT INTO model_registry VALUES(?,?,?,?)",
            (run, "paper", 3, "fixture"),
        )
        jobs.sql(
            db,
            "INSERT INTO paper_accounts VALUES(?,?,?)",
            (run, 1, encode(dict(ledger=dict(frozen_reason="")))),
        )
        assert center.overview(db)["limited"] == 1
        assert center.overview(db)["approved"] == 0
        jobs.sql(db, "UPDATE paper_stop SET frozen=1")
        assert not center.overview(db)["limited"]
        assert center.overview(db)["approved"] == 0
        monkeypatch.setattr(protocol, "utc", lambda: "2025-03-02T22:00:00+00:00")
        assert "过期" in protocol.admission_error(db, run, 3)


@pytest.mark.parametrize("invested", [False, True])
def test_account_receipts_windows_renewal_and_stale_holdings(
    tmp_path, monkeypatch, invested
):
    monkeypatch.setenv("AFQ_VALIDATION_MIN_EXCESS_BP", "25")
    from afq import profit_watch, policy
    from tests.validation_fixture import sealed_approval

    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    run = "3" * 32
    axis = ["FIXA", "FIXB", "FIXC", "SPY"]
    report = dict(run_id=run)
    book = dict(
        id="one",
        model=run,
        version=3,
        mode="auto",
        strategy="ensemble",
        watch=axis,
        initial=policy.CAPITAL,
        capital=policy.CAPITAL,
        fee=policy.FEE,
        slip=policy.COST_BP,
        lag=1,
    )
    dates = data.sessions("2025-01-02", "2026-04-30").index[:253]
    with jobs.connect() as db:
        sealed_approval(db, run, 3, axis, stamp="2025-01-01T22:00:00+00:00")
        for i, d in enumerate(dates):
            day = str(d.date())
            stamp = day + "T22:00:00+00:00"
            monkeypatch.setattr(profit_watch, "utc", lambda stamp=stamp: stamp)
            monkeypatch.setattr(protocol, "utc", lambda stamp=stamp: stamp)
            fills = (1 + i // 20) if invested else 0
            book.update(fills=fills, chain=data.digest(day.encode()))
            event = dict(
                account_id="one",
                kind="DAY",
                day=day,
                net_return=i * 0.0001 if invested else 0.0,
                nav=policy.CAPITAL + (i * 1000 if invested else 0),
                cost=fills * 100,
                seq=i + 1,
                current_dd=0,
                positions=["FIXA"] if invested or i == 252 else [],
                prices=["FIXA"] if i != 252 else [],
            )
            if not i:
                for mode in ("manual", "replay", "shadow"):
                    with pytest.raises(ValueError):
                        profit_watch.account_day(
                            db, book | dict(mode=mode), event, report
                        )
            watch = profit_watch.account_day(db, book, event, report)
            if i in (28, 29, 30):
                assert profit_watch.full_weight(db, run, 3, "one") == (
                    invested and i >= 29
                )
                assert not profit_watch.full_weight(db, run, 3, "other")
            if i == 251:
                assert set(watch["windows"]) == set(map(str, protocol.WINDOWS))
                from afq.validation_kpis import paper

                live = paper(db, dict(run=run, paper=watch), 30)
                assert live["metrics"]["cost"] == watch["windows"]["30"]["cost_usd"]
                assert live["metrics"]["net"] == pytest.approx(
                    watch["windows"]["30"]["net"]
                )
                assert live["metrics"]["excess"] is None
                assert watch["windows"]["252"]["cost_usd"] == fills
                assert watch["state"] == (
                    "NORMAL" if invested else "INSUFFICIENT_EVIDENCE"
                )
                assert (
                    bool(protocol.admission_error(db, run, 3, account=book)) != invested
                )
                assert protocol.admission_error(
                    db, run, 3, account=book | dict(id="other")
                )
        assert watch["state"] == "SUSPENDED"
        assert profit_watch.current(db, run) in profit_watch.BLOCK
        assert profit_watch.account_day(db, book, event, report) is None
