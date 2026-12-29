"""Isolated unit fixtures only. Never import into a development or paper database."""

from datetime import date, timedelta

import pytest
from afq import jobs, opex
from afq.data import digest, save, utc
from .test_pipeline import local_env


def costs_fixture(tmp_path, months=12):
    def artifact(name):
        file = tmp_path / name
        file.write_bytes(("fixture-" + name).encode())
        return dict(file=name, sha256=digest(file.read_bytes()))

    rows = []
    day = date.fromisoformat(utc()[:10]).replace(day=1)
    for _ in range(months):
        day = (day - timedelta(days=1)).replace(day=1)
        for category in opex.CATEGORIES:
            name = f"mock-{day}-{category}"
            rows.append(
                dict(
                    category=category,
                    period=str(day)[:7],
                    basis=opex.BASIS,
                    bill=artifact(name),
                    allocation=artifact("allocation.txt"),
                    statement_id=name,
                    settled_usd_cents=200,
                    allocation_bps=5000,
                    prepared_by="fixture",
                    reviewer="test-audit",
                    approved=True,
                )
            )
    path = tmp_path / "mock.json"
    save(path, dict(statements=rows))
    with jobs.connect() as db:
        assert opex.append(db, path) == len(rows)
    return rows, path


def test_coverage_requires_receipts_before_training(monkeypatch, tmp_path):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    rid = jobs.submit("unverified", 1, True, annual_cost_usd=36)
    rows, path = costs_fixture(tmp_path)
    _, _, params = jobs.claim(rid)
    with jobs.connect() as db:
        with pytest.raises(ValueError, match="凭据"):
            opex.require(db, params, {})
        assert opex.append(db, path) == 0
        yearly = opex.annual(db, utc())
        assert yearly["annual_cost_usd"] == 36 and yearly["complete"]
        year = yearly["start"]
        a = opex.coverage(db, year, year[:8] + "13")
        b = opex.coverage(db, year[:8] + "14", yearly["end"])
        assert a["incremental_cents"] + b["incremental_cents"] == 3600
    rows[0]["allocation_bps"] = 1
    save(path, dict(statements=rows))
    with pytest.raises(ValueError, match="重复"):
        with jobs.connect() as db:
            opex.append(db, path)
    (tmp_path / rows[0]["bill"]["file"]).write_bytes(b"x")
    with pytest.raises(ValueError, match="摘要"):
        with jobs.connect() as db:
            opex.append(db, path)


def test_capacity_missing_is_unknown(monkeypatch, tmp_path):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    with jobs.connect() as db:
        empty = opex.annual(db, utc())
    costs_fixture(tmp_path)
    with jobs.connect() as db:
        full = opex.annual(db, utc())

    def row(value):
        return dict(final_usd=value, frozen=False, max_drawdown=0.12)

    case = dict(
        strategies=dict(equal=row(100000), ensemble=row(100025.01)),
        passed=True,
        impact_bp=1,
        participation=0.01,
        spread_bp=1,
    )
    report = dict(
        reconciled=True,
        protocol=dict(competition="AFQ-12", axis=["a", "SPY"]),
        backtest=dict(dates=[full["start"], full["end"]]),
        competition=dict(robustness=dict(capacity={"100000": case})),
    )
    assert (
        opex.compare(report, empty)["capital_usd"]["100000"][
            "after_operations_net_return"
        ]
        is None
    )
    z = opex.compare(report, full)["capital_usd"]["100000"]
    assert z["break_even_cents"] == 2501 and z["after_operations_excess_cents"] == -1099
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE operating_statements SET body='{}'")
        with pytest.raises(ValueError, match="校验"):
            opex.annual(db, utc())
