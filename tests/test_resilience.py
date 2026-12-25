"""Training durability, resource limits and new API controls."""

from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pytest
import torch
from fastapi.testclient import TestClient
from afq import jobs, data
from afq.api import app
from afq.checkpoints import EpochCheckpoint
from afq.models import Forecast, split
from .test_pipeline import local_env, fixture, TOKEN


def test_rust_randomized_integer_reference():
    from afq.execution import CORE

    if not CORE:
        pytest.skip("requires the compiled Rust core")
    rng = np.random.default_rng(2012)
    for _ in range(2048):
        nav, price, weight, qty, held, fee, bps = map(
            int,
            rng.integers(
                [1, 1, 0, -1000, 0, 0, 0],
                [1000000000, 10000000, 10001, 1001, 1001, 400, 1001],
            ),
        )
        assert CORE.target(nav, price, weight, 10000) == nav * weight // (10000 * price)
        impact = (price * bps + 9999) // 10000
        px = price + (1 if qty > 0 else -1) * impact
        assert CORE.execution_price(price, qty, bps) == (px if qty and px > 0 else -1)
        cash = nav - qty * price - fee
        assert CORE.settle(nav, held, qty, price, fee) == (
            cash if qty and cash >= 0 and held + qty >= 0 else -1
        )


def test_checkpoint_continuation_and_integrity(tmp_path):
    _, names, x, y = data.features(data.validate(fixture()))
    t, v, _ = split(700)
    stats = x[t].reshape(-1, len(names))
    torch.set_num_threads(2)

    def run(n, checkpoint):
        torch.manual_seed(54)
        model = Forecast(names, stats.mean(0), stats.std(0).clip(min=1e-9))
        model.checkpoint = checkpoint
        model.train_tcn(x, y, t, v, n, 54, lambda: None, np.ones_like(y, bool))
        return model

    path = tmp_path / "sample.pt"
    cp = EpochCheckpoint(path, {"source": "fixed"})
    ref = run(2, None)
    run(1, cp)
    restored = run(2, cp)
    assert restored.resumed_epochs == 1 and restored.history == ref.history
    for a, b in zip(restored.net.parameters(), ref.net.parameters(), strict=True):
        assert torch.equal(a, b)
    assert EpochCheckpoint(path, {"source": "changed"}).read() is None
    path.write_bytes(path.read_bytes()[:-8])
    with pytest.raises(ValueError, match="损坏"):
        cp.read()


def test_queue_concurrency_priority_and_expiry(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    later = jobs.submit("ordinary", 1)
    first = jobs.submit("auto-data", 1)
    with ThreadPoolExecutor(max_workers=4) as pool:
        records = [r for r in pool.map(lambda _: jobs.claim(), range(4)) if r]
    assert len(records) == 1 and records[0][0] == first
    assert jobs.claim(later) is None
    assert jobs.cancel(first)
    assert jobs.claim(later)
    monkeypatch.setenv("AFQ_MAX_MEMORY_MB", "1")
    monkeypatch.setattr(jobs, "resident_mb", lambda: 100)
    with pytest.raises(RuntimeError, match="内存"):
        jobs.Budget(later, "").check()


def test_operations_and_dynamic_unavailable_or_corrupt(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    paths = [r.path for r in app.routes if hasattr(r, "path")]
    for path in ("/api/v1/data/dynamic", "/api/v1/operations"):
        assert paths.count(path) <= 1
    with TestClient(app, headers={"Authorization": "Bearer " + TOKEN}) as client:
        ops = client.get("/api/v1/operations").raise_for_status().json()
        assert ops["training_concurrency"] == 1 and ops["gpu_available"] is None
        assert not ops["backup"]["available"]
        assert not client.get("/api/v1/data/dynamic").json()["available"]
        data.save(tmp_path / "dynamic" / "summary.json", {})
        assert client.get("/api/v1/data/dynamic").status_code == 409
