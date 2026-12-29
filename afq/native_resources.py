"""Thin afq_core ABI adapter. Also used by the Windows bridge without torch/scipy."""

import ctypes as ct
from functools import cache
from pathlib import Path
import sys

MIB = 1 << 20


class Process(ct.Structure):
    _fields_ = [("seconds", ct.c_double), ("rss", ct.c_int64), ("peak", ct.c_int64)]


class System(ct.Structure):
    _fields_ = [
        ("cpu_count", ct.c_int64),
        ("cpu_limit", ct.c_double),
        ("memory_limit", ct.c_int64),
        ("memory_free", ct.c_int64),
        ("cpu_utilization", ct.c_double),
        ("cpu_cores", ct.c_double),
    ]


class Gpu(ct.Structure):
    _fields_ = [
        ("utilization", ct.c_double),
        ("free", ct.c_int64),
        ("total", ct.c_int64),
        ("name", ct.c_char * 96),
    ]


class AllocatorApi(ct.Structure):
    _fields_ = [
        (name, ct.c_void_p)
        for name in (
            "PyObject_CallNoArgs",
            "PyMapping_GetItemString",
            "PyLong_AsLongLong",
            "Py_DecRef",
        )
    ]


_path = (
    Path(__file__).resolve().parents[1]
    / "target"
    / "release"
    / ("afq_core.dll" if sys.platform == "win32" else "libafq_core.so")
)
_lib = ct.CDLL(str(_path)) if _path.is_file() else None
if _lib is not None:
    for _name, _args, _result in (
        ("afq_process", [], Process),
        ("afq_system", [ct.c_bool], System),
        ("afq_free_bytes", [ct.c_char_p], ct.c_int64),
        ("afq_gpu", [ct.c_char_p], Gpu),
    ):
        _fn = getattr(_lib, _name)
        _fn.argtypes = _args
        _fn.restype = _result


def core():
    if _lib is None:
        raise RuntimeError("缺少 Rust 资源采集模块，请先执行 cargo build --release")
    return _lib


def free_bytes(root):
    value = core().afq_free_bytes(str(root).encode("utf-8"))
    return value if value >= 0 else None


def mib(value):
    return value // MIB if value >= 0 else None


def system(sample=False):
    s = core().afq_system(sample)
    return dict(
        cpu_count=s.cpu_count if s.cpu_count > 0 else None,
        container_cpus=round(s.cpu_limit, 2) if s.cpu_limit > 0 else None,
        container_memory_mb=mib(s.memory_limit),
        memory_free_mb=mib(s.memory_free),
        cpu_utilization=s.cpu_utilization if 0 <= s.cpu_utilization <= 1 else None,
        cpu_cores=s.cpu_cores if s.cpu_cores >= 0 else None,
    )


def gpu(uuid=None):
    g = core().afq_gpu(uuid)
    return dict(
        gpu_name=g.name.decode("utf-8", "replace") or None,
        gpu_free_mb=mib(g.free),
        gpu_total_mb=mib(g.total),
        gpu_utilization=g.utilization if 0 <= g.utilization <= 1 else None,
    )


@cache
def _allocator():
    # PyDLL keeps the GIL while Rust queries PyTorch's in-process allocator.
    native = ct.PyDLL(str(_path), handle=core()._handle).afq_allocated_bytes
    native.argtypes = [ct.POINTER(AllocatorApi), ct.py_object, ct.c_bool]
    native.restype = ct.c_int64
    api = AllocatorApi(
        *(
            ct.cast(getattr(ct.pythonapi, name), ct.c_void_p)
            for name, _ in AllocatorApi._fields_
        )
    )
    return native, api


def allocated_mb(peak=False):
    import torch

    native, api = _allocator()
    try:
        return mib(native(ct.byref(api), torch.cuda.memory_stats, peak))
    except (KeyError, TypeError, RuntimeError, OverflowError):
        return None
