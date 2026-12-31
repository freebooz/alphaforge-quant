"""Bounded, process-local timings. Trading decisions never depend on telemetry."""

from collections import Counter, defaultdict, deque
from functools import wraps
from threading import Lock
from time import perf_counter_ns
import numpy as np
from . import resources,rooms

_started = perf_counter_ns()
_cpu = resources.cpu_seconds()
_lock = Lock()
_times = defaultdict(lambda: deque(maxlen=512))
_failures = Counter()
_streams = {}


def timed(name):
    def decorate(fn):
        @wraps(fn)
        def measure(*args, **kwargs):
            start = perf_counter_ns()
            try:
                return fn(*args, **kwargs)
            except Exception:
                with _lock:
                    _failures[rooms.current.get(),name] += 1
                raise
            finally:
                duration = (perf_counter_ns() - start) / 1000
                with _lock:
                    _times[rooms.current.get(),name].append(duration)

        return measure

    return decorate


def stream(feed, connected, failed=False):
    with _lock:
        v = _streams.setdefault((rooms.current.get(),feed), dict(connections=0, errors=0))
        v.update(connected=connected)
        v["connections"] += int(connected)
        v["errors"] += int(failed)


def snapshot(root):
    with _lock:
        durations = {k: list(v) for (room,k), v in _times.items() if room==rooms.current.get()}
        streams = {k: v.copy() for (room,k), v in _streams.items() if room==rooms.current.get()}
        failed = {k:v for (room,k),v in _failures.items() if room==rooms.current.get()}
    seconds = (perf_counter_ns() - _started) / 1e9
    host = resources.status(root)
    cpu = resources.elapsed_cpu(_cpu)
    return dict(
        uptime_s=int(seconds),
        cpu_cores=round(cpu / max(seconds, 0.001), 4) if cpu is not None else None,
        resident_mib=resources.resident_mb(),
        worker_mib=host["memory_mb"],
        free_gib=round(host["free_bytes"] / 2**30, 2) if host["free_bytes"] is not None else None,
        gpu=host["gpu_available"],
        gpu_utilization=host["gpu_utilization"],
        streams=streams,
        failures=failed,
        timings={
            k: dict(n=len(v), us=np.percentile(v, [50, 95, 99]).round(2).tolist())
            for k, v in durations.items()
        },
    )
