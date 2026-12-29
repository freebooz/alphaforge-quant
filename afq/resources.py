"""Bounded training and read-only operating state for the local console."""

import os
import sys
import time
import shutil

from .data import load, save, utc


def resident_mb():
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [
                ("size", wintypes.DWORD),
                ("faults", wintypes.DWORD),
                ("peak", ctypes.c_size_t),
                ("current", ctypes.c_size_t),
                ("rest", ctypes.c_size_t * 6),
            ]

        stats = Counters()
        stats.size = ctypes.sizeof(stats)
        handle = ctypes.c_void_p(-1)
        if not ctypes.windll.psapi.GetProcessMemoryInfo(
            handle, ctypes.byref(stats), stats.size
        ):
            return None
        return int(stats.current // 1048576)
    if sys.platform == "linux":
        from pathlib import Path

        try:
            return (
                int(Path("/proc/self/statm").read_text().split()[1])
                * os.sysconf("SC_PAGE_SIZE")
                // 1048576
            )
        except (OSError, ValueError, IndexError):
            pass
    import resource

    return int(
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        // (1048576 if sys.platform == "darwin" else 1024)
    )


def worker_state(root):
    import torch

    available = torch.cuda.is_available()
    device = {}
    if available:
        free, total = torch.cuda.mem_get_info()
        device = dict(
            gpu_name=torch.cuda.get_device_name(),
            gpu_free_mb=free // 1048576,
            gpu_total_mb=total // 1048576,
            cuda=torch.version.cuda,
        )
    save(
        root / "worker.json",
        dict(
            time=time.time(),
            mode="paper",
            cpu_limit=2,
            memory_mb=resident_mb(),
            gpu_available=available,
            train_device=os.getenv("AFQ_TRAIN_DEVICE", "auto"),
            **device,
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

    state = read(
        root / "worker.json",
        (
            "memory_mb",
            "gpu_available",
            "gpu_name",
            "gpu_free_mb",
            "gpu_total_mb",
            "cuda",
            "train_device",
            "max_seconds",
            "max_memory_mb",
            "min_free_mb",
            "cpu_limit",
        ),
    )
    backup = read(root / "backup-status.json", ("verified_at", "runs"))
    backup["available"] = bool(backup["verified_at"])
    return dict(
        **state,
        cpu_count=os.cpu_count(),
        training_concurrency=1,
        backup=backup,
        observed_at=utc(),
        free_bytes=shutil.disk_usage(root).free,
    )
