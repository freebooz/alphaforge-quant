"""Explicit CUDA endurance check: pytest -q tests/strategy_continuous_soak.py.

All grants, clocks, snapshots, registrations and portfolios are confined to the
synthetic pytest workspace. The observations carry no real forward credit.
"""

from afq import jobs, strategy_jobs as queue, strategy_continuous as portfolios
from .test_strategy_continuous import observation, deliver


def test_two_cycles_with_restarts(tmp_path, monkeypatch):
    uid, cal, bars, cfg = observation(tmp_path, monkeypatch, days=1472, device="cuda")
    epochs = []
    for seq in range(1, 261):
        day = deliver(monkeypatch, cal, bars, cfg, 1209 + seq)
        monkeypatch.setattr(queue.idle, "next_check", 0, raising=False)
        if queue.idle():
            epochs.append(seq)
        assert portfolios.run(uid) == 0
        with jobs.connect() as db:
            m = portfolios.overview(db)[0]
            assert (m["sessions"], m["day"]) == (seq, day)
            assert not m["backup"]
    with jobs.connect() as db:
        result = portfolios.detail(db, uid)
        assert len(result["curve"]) == 260 and result["record"]["device"] == "cuda"
        assert set(result["record"]["windows"]) == {"20", "60", "120", "250"}
        assert epochs == [126, 252]
        assert not m["request"] and m["failures"] == 3
        assert [
            e["event"] for e in m["events"] if e["event"] in ("research", "rejected")
        ] == ["rejected", "research", "rejected", "research", "rejected"]
        assert not jobs.sql(db, "SELECT 1 FROM sim_accounts").fetchone()
        assert (
            jobs.sql(db, "SELECT count(*) n FROM strategy_evidence").fetchone()["n"]
            == 3
        )
        print(
            "Synthetic CUDA sessions",
            len(result["curve"]),
            "automatic studies",
            epochs,
            "head",
            result["head"],
        )
