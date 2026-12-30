"""Adapters for server-side Rust inventory counters."""

import ctypes as ct
from functools import wraps
from time import perf_counter_ns
from .native_resources import _lib


def counter(name, result, *types):
    fn = getattr(_lib, name, None)
    if fn:
        fn.argtypes = types
        fn.restype = result
    return fn


tree = counter("afq_tree_bytes", ct.c_int64, ct.c_char_p)
track = counter("afq_query_time", None, ct.c_int64, ct.c_int64)
sample = counter("afq_inventory_counters", None, ct.POINTER(ct.c_int64), ct.c_size_t)
adapter = counter("afq_adapter_counter", ct.c_int64, ct.c_uint32)


def storage(path):
    value = tree(str(path).encode()) if tree else -1
    return value if value >= 0 else None


def timed(fn):
    @wraps(fn)
    def query(*args, **kwargs):
        if not track:
            return fn(*args, **kwargs)
        start = perf_counter_ns()
        track(-1, 0)
        rows = 0
        try:
            response = fn(*args, **kwargs)
            rows = len(response.get("items", []))
            return response
        finally:
            track((perf_counter_ns() - start) // 1000, rows)

    return query


def read():
    values = (ct.c_int64 * 12)(*([-1] * 12))
    if sample:
        sample(values, len(values))
    fields = "active total rows p95_us read_bytes write_bytes rx tx threads rss_kib container_read container_write".split()
    result = {k: (v if v >= 0 else None) for k, v in zip(fields, values)}
    return result


def gpu_sensors():
    result = {}
    if adapter:
        for i, k in enumerate(("temperature", "milliwatts")):
            v = adapter(i)
            result[k] = v if v >= 0 else None
    return result
