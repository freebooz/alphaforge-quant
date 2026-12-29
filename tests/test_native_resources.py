"""Exercise the real Rust ABI in Windows development and the Linux image."""

import time
from types import SimpleNamespace

import pytest
import torch

from afq import api, data, jobs, native_resources as native, resources, sim_monitor
from automation import executor
from .test_pipeline import local_env


def test_process_and_disk_counters(tmp_path):
    directory = tmp_path / "资源目录"
    directory.mkdir()
    assert native.free_bytes(directory) > 0
    assert native.free_bytes(directory / "missing") is None
    with pytest.raises(RuntimeError, match="磁盘"):
        resources.budget_free_bytes(directory / "missing")
    p = native.core().afq_process()
    assert p.peak > 0 and p.rss > 0 and p.seconds >= 0
    assert resources.elapsed_cpu(p.seconds) >= 0
    assert resources.resident_mb() > 0
    s = native.system()
    assert s["cpu_count"] > 0 and s["memory_free_mb"] > 0
    assert s["cpu_cores"] is s["cpu_utilization"] is None
    native.system(sample=True)
    time.sleep(0.15)
    s = native.system(sample=True)
    assert s["cpu_cores"] >= 0 and 0 <= s["cpu_utilization"] <= 1


def test_heartbeat_and_public_views_on_cpu_worker(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(
        native.core(),
        "afq_gpu",
        lambda uuid: native.Gpu(0, 2 * native.MIB, 8 * native.MIB, b"Test GPU"),
    )
    resources.worker_state(tmp_path)
    for s in (api.operations(), api.training_live()["device"]):
        assert s["collector"] == "rust" and s["gpu_available"] is False
        assert s["gpu_utilization"] == 0 and s["gpu_name"] == "Test GPU"
        assert s["gpu_free_mb"] == 2 and s["gpu_total_mb"] == 8
        assert s["memory_mb"] > 0 and s["free_bytes"] > 0
    assert sim_monitor.snapshot(tmp_path)["gpu_utilization"] == 0
    monkeypatch.setattr(executor, "RUNTIME", tmp_path)
    host = executor.resources()
    assert host["gpu_percent"] == 0 and 0 <= host["cpu_percent"] <= 100
    assert host["disk_free_mb"] > 0 and host["memory_free_mb"] > 0
    assert host["collector"] == "rust"


def test_gpu_uuid_and_unavailable_values(monkeypatch):
    calls = []

    def query(uuid):
        calls.append(uuid)
        return native.Gpu(-1, -1, -1, b"")

    monkeypatch.setattr(native.core(), "afq_gpu", query)
    monkeypatch.setattr(torch.cuda, "current_device", lambda: 0)
    for value in ("abc", "GPU-abc", "MIG-abc", None):
        monkeypatch.setattr(
            torch.cuda,
            "get_device_properties",
            lambda index: SimpleNamespace(uuid=value),
        )
        assert all(v is None for v in resources.training_gpu().values())
    assert calls == [b"GPU-abc", b"GPU-abc", b"MIG-abc", b""]


@pytest.mark.parametrize(
    "collector,stamp",
    [
        ("rust", -91),
        ("rust", 100),
        ("rust", "corrupt"),
        ("old", 0),
    ],
)
def test_stale_or_legacy_values_not_served(tmp_path, collector, stamp):
    data.save(
        tmp_path / "worker.json",
        dict(
            time=stamp if isinstance(stamp, str) else time.time() + stamp,
            collector=collector,
            memory_mb=77,
            cpu_cores=1.25,
            gpu_available=True,
            gpu_utilization=0.8,
            gpu_total_mb=8,
            gpu_free_mb=0,
        ),
    )
    result = resources.status(tmp_path)
    for key in (
        "collector",
        "memory_mb",
        "cpu_cores",
        "gpu_available",
        "gpu_utilization",
        "gpu_total_mb",
        "gpu_free_mb",
    ):
        assert result[key] is None


def test_allocator_peak_is_distinct_from_card_usage(monkeypatch):
    stats = {
        "allocated_bytes.all.peak": 9 * native.MIB,
        "allocated_bytes.all.current": 0,
    }
    monkeypatch.setattr(torch.cuda, "memory_stats", lambda: stats)
    assert native.allocated_mb() == 0
    assert native.allocated_mb(peak=True) == 9
    stats.clear()
    assert native.allocated_mb() is None
