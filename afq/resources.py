"""Bounded training and read-only operating state for the local console."""

import os
import time

from . import native_resources as native
from .data import load, save, utc


# Budget checks fail closed. Display APIs keep unavailable readings nullable.
def budget_free_bytes(root):
    size = native.free_bytes(root)
    if size is None:
        raise RuntimeError("无法读取磁盘余量，暂停任务")
    return size


def resident_mb():
    rss = native.mib(native.core().afq_process().rss)
    if rss is None:
        raise RuntimeError("无法读取工作进程内存，暂停任务")
    return rss


def cpu_seconds():
    value = native.core().afq_process().seconds
    return value if value >= 0 else None


def elapsed_cpu(start):
    end = cpu_seconds()
    return (
        end - start if end is not None and start is not None and end >= start else None
    )


def training_gpu():
    import torch

    # Map the CUDA logical device to a physical UUID, even with CUDA_VISIBLE_DEVICES.
    try:
        props = torch.cuda.get_device_properties(torch.cuda.current_device())
        uuid = str(getattr(props, "uuid", "") or "")
    except (RuntimeError, AssertionError, ValueError):
        uuid = ""
    if uuid and not uuid.startswith(("GPU-", "MIG-")):
        uuid = "GPU-" + uuid
    return native.gpu(uuid.encode())


def worker_state(root):
    import torch

    from .browser_native import gpu_sensors
    available = torch.cuda.is_available()
    system = native.system(sample=True)
    device = training_gpu() if available else native.gpu()
    save(
        root / "worker.json",
        dict(
            time=time.time(),
            mode="paper",
            collector="rust",
            cpu_limit=system["container_cpus"],
            memory_mb=native.mib(native.core().afq_process().rss),
            gpu_available=available,
            cuda=torch.version.cuda if available else None,
            train_device=os.getenv("AFQ_TRAIN_DEVICE", "auto"),
            **system,
            **device,
            **gpu_sensors(),
            max_seconds=int(os.environ.get("AFQ_MAX_SECONDS", "3600")),
            max_memory_mb=int(os.environ.get("AFQ_MAX_MEMORY_MB", "3072")),
            min_free_mb=int(os.environ.get("AFQ_MIN_FREE_MB", "512")),
        ),
    )


def status(root):
    def read(path, keys):
        try:
            data = load(path)
            return {k: data.get(k) for k in keys}
        except (OSError, ValueError, AttributeError):
            return dict.fromkeys(keys)

    readings = (
        "cpu_cores",
        "cpu_utilization",
        "memory_mb",
        "memory_free_mb",
        "gpu_available",
        "gpu_name",
        "gpu_free_mb",
        "gpu_total_mb",
        "gpu_utilization",
        "temperature",
        "milliwatts",
        "cuda",
    )
    state = read(
        root / "worker.json",
        (
            "time",
            "collector",
            "cpu_count",
            "cpu_limit",
            "container_memory_mb",
            "container_cpus",
            "train_device",
            "max_seconds",
            "max_memory_mb",
            "min_free_mb",
            *readings,
        ),
    )
    stamp = state["time"]
    if not isinstance(stamp, (int, float)) or not 0 < stamp <= time.time() + 5:
        state["time"] = None
    if state["collector"] != "rust" or not state["time"] or time.time() - stamp > 90:
        state.update(dict.fromkeys(readings))
        state["collector"] = None
    # A worker's cgroup is not the API's cgroup. Preserve its actual limits.
    if not state["collector"]:
        system = native.system()
        for key in ("cpu_count", "container_memory_mb", "container_cpus"):
            state[key] = system[key]
        state["cpu_limit"] = system["container_cpus"]
    backup = read(root / "backup-status.json", ("verified_at", "runs", "snapshots", "backup_id", "failure", "failed_at"))
    backup["available"] = bool(backup["verified_at"]) and not backup["failure"]
    return dict(
        **state,
        training_concurrency=1,
        backup=backup,
        observed_at=utc(),
        free_bytes=native.free_bytes(root),
    )
