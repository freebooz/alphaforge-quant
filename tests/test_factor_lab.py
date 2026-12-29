import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest
from fastapi.testclient import TestClient

from afq import data, jobs, outcomes
from afq.api import app
from afq.factor_api import Plan
from afq.factor_engine import HORIZONS, Engine, Store, define, inputs, parse, presets
from afq.factor_jobs import claim, control, submit
from afq.factor_study import bounded, groups, rank_ic, stats

from .test_pipeline import TOKEN, fixture, local_env


@pytest.mark.parametrize(
    "expr",
    [
        "lag(tr,-2)",
        "pct(close,0)",
        "ret+volume",
        "ret-ret",
        "tr[0]",
        "ret.mean()",
        "eval(ret)",
        "mean(ret,1000)",
        "mean(ret,2.3)",
        "4",
        "quantile(ret,20,2)",
        "unknown",
    ],
)
def test_formula_guards(expr):
    with pytest.raises(ValueError):
        parse(expr)


def test_rank_and_cashflow():
    a = np.tile([0.0, 1, 2, 3, 4], (100, 1))
    assert np.allclose(rank_ic(a, -a), -1)
    assert stats(a, -a, 5)["periods"] == 20
    assert groups(a, -a) == [0, -1, -2, -3, -4]
    assert not groups(a[:, :4], -a[:, :4])
    assert parse("ret+tr").key == parse("tr+ret").key
    w = bounded([3, 100, 1, 1], ["a", "a", "b", "c"])
    assert (
        w.sum() == pytest.approx(1) and max(w) <= 0.400001 and sum(w[:2]) <= 0.55000001
    )
    with pytest.raises(ValueError):
        bounded([1] * 3, ["a"] * 3)
    raw = fixture(380)
    raw.loc[4, "dividend"] = 9.0
    raw.loc[8, "split"] = 2.0
    panel = data.features(data.validate(raw))[0]
    active = np.ones((380, 3), bool)
    active[30, 0] = False
    features = inputs(panel, active)
    engine = Engine(features, active)
    labels = outcomes.horizon_targets(panel, active, HORIZONS)
    assert labels[3]["return"][3, 0] == pytest.approx(raw.close[6] / raw.open[4] - 1)
    assert np.isnan(labels[3]["return"][-3:]).all()
    assert features["ret"].iat[8, 0] == pytest.approx(
        raw.close[8] * 2 / raw.close[7] - 1
    )
    assert features["volume"].iat[8, 0] == raw.volume[8] / 2
    assert np.isnan(engine.compute(parse("rank(tr)")).iat[30, 0])
    assert engine.compute(parse("pct(tr,250)")).iloc[:250].isna().all().all()
    assert engine.compute(parse("tr/(ret*0)")).isna().all().all()
    assert len(set(p["id"] for p in presets())) == len(presets())


def test_incremental_revision_and_parallel(tmp_path):
    def prepare(n, rev, key):
        bars = fixture(n)
        bars.loc[390:395, "volume"] *= rev
        p = data.features(data.validate(bars))[0]
        a = np.ones((n, 3), bool)
        return Store(tmp_path, p, a, dict(sha256=key)), Engine(inputs(p, a), a)

    specs = [
        define("x", "test", s)
        for s in [
            "mean(volume,20)",
            "pct(tr,250)",
            "rank(diff(tr,5))",
            "ema(ret,10)",
            "std(ret,20)",
        ]
    ]
    for i, (n, rev) in enumerate([(405, 1), (425, 1), (425, 2)]):
        store, engine = prepare(n, rev, str(i))
        with ThreadPoolExecutor(2) as pool:
            ref = list(
                pool.map(
                    lambda d: Engine(engine.fields, engine.active).compute(
                        parse(d["expr"])
                    ),
                    specs,
                )
            )
        values = [store.value(d) for d in specs]
        for v, truth, d in zip(values, ref, specs):
            np.testing.assert_allclose(v, truth, atol=1e-10, equal_nan=True)
            np.testing.assert_array_equal(store.value(d), v)
        if i:
            assert store.incremental == 4
        assert store.hits == len(specs)
        store.finish()


def test_research_api_and_lease(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    monkeypatch.setenv(
        "AFQ_DATA_GRANTS",
        '{"local":{"uses":["local","retention","factor","training","backtest","validation"],"expires":"2099-01-01T00:00:00Z","evidence":"testing"}}',
    )
    jobs.migrate()
    jobs.migrate()
    path = tmp_path / "p.parquet"
    fixture(1100).assign(member=True).to_parquet(path, index=False)
    _, meta = data.snapshot(tmp_path, path)
    sid = meta["snapshot"]
    client = TestClient(app, headers={"Authorization": "Bearer " + TOKEN})
    root = "/api/v1/factors"
    f = dict(name="test", expr="diff(tr,12)")
    r = client.post(root + "/preview/" + sid, json=f)
    assert r.status_code == 200 and len(r.json()["dates"]) == 60
    item = client.post(root + "/versions", json=f).json()
    assert client.post(root + "/versions", json=f).status_code == 422
    info = dict(**f, code=item["code"], revision=1, enabled=False)
    assert client.post(root + "/versions", json=info).status_code == 200
    assert client.post(root + "/versions", json=info).status_code == 422
    assert len(client.get(root + "/versions/" + item["code"]).json()) == 2
    with jobs.connect() as db:
        jid = submit(db, Plan(snapshot=sid).checked())
    assert claim()[0] == jid
    with jobs.connect() as db:
        control(db, jid, "pause")
    assert not claim()
    with jobs.connect() as db:
        control(db, jid, "continue")
    _, owner, _ = claim()
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE factor_studies SET lease=?", (time.time() - 1,))
    again = claim()
    assert again[0] == jid and again[1] != owner
    with jobs.connect() as db:
        control(db, jid, "stop")
    assert not claim()
    assert client.get(root + "/studies/" + jid).json()["state"] == "cancelled"


def test_account_feedback_requires_matching_source_and_destination(
    tmp_path, monkeypatch
):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    with jobs.connect() as db:
        for account, mode in (("one", "replay"), ("two", "manual")):
            jobs.sql(
                db,
                "INSERT INTO sim_accounts VALUES(?,?,?,?,?,?)",
                (account, account, mode, 1, "{}", "fixture"),
            )
            jobs.sql(
                db,
                "INSERT INTO sim_events VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    account,
                    1,
                    "k",
                    "REVIEW",
                    "XYZ",
                    "order",
                    "1700000000000",
                    "t",
                    '{"realized":-125}',
                ),
            )
        for account, seq, target in (
            ("one", 1, "因子库"),
            ("two", 1, "交易策略中心"),
            ("two", 2, "因子库"),
        ):
            jobs.sql(
                db,
                "INSERT INTO sim_feedback VALUES(?,?,?,?)",
                (account, seq, target, "{}"),
            )
    from afq.factor_api import dashboard

    result = dashboard()
    assert [(v["account"], v["mode"]) for v in result["simulation_feedback"]] == [
        ("one", "replay")
    ]
    assert result["simulation_feedback"][0]["realized_usd"] == -1.25
    assert not result["studies"]


def test_latent_prefix_and_reload():
    from afq.factor_latent import discover, infer

    raw = fixture(550)
    panel = data.features(data.validate(raw))[0]
    active = np.ones((550, 3), bool)

    def train(p):
        engine = Engine(inputs(p, active), active)

        def read(d):
            return engine.compute(parse(d["expr"])).to_numpy()

        values, defs = discover(
            presets(), read, active, 350, {"sha256": "snapshot"}, 11
        )
        refs = {d["id"]: d for d in presets()}
        card = defs[0]["model"]
        x = np.stack([read(refs[k]) for k in card["inputs"]], axis=2)
        out = infer(x, card)
        assert len(defs) == 3
        np.testing.assert_allclose(values[defs[0]["id"]], out[:, :, 0], equal_nan=True)
        return out, card

    a, card = train(panel)
    panel["close"].iloc[390:] *= 1.2
    b, card2 = train(panel)
    assert card == card2
    np.testing.assert_allclose(a[:390], b[:390], equal_nan=True)


def test_shared_training_recipe_and_order():
    from afq import learning

    bars = data.validate(fixture(420).assign(member=True))
    plan = learning.recipe()
    panel, names, x, _ = learning.inputs(bars, plan)
    engine = Engine(inputs(panel, np.ones((420, 3), bool)), np.ones((420, 3), bool))
    for name, d in plan["factors"].items():
        v = engine.compute(parse(d["expr"])).to_numpy()
        np.testing.assert_allclose(x[180:, :, names.index(name)], v[180:], rtol=1.0e-6)
