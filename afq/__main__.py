import argparse
import os
from pathlib import Path
from uuid import uuid4
import time
import json
from . import jobs
from .data import load, snapshot
from .evidence import verify as verify


def main():
    p = argparse.ArgumentParser(prog="python -m afq")
    p.add_argument(
        "op",
        choices=[
            "migrate",
            "doctor",
            "worker",
            "research",
            "collect",
            "history",
            "status",
            "verify",
            "enqueue",
            "check-worker",
        ],
    )
    p.add_argument("--as-of")
    p.add_argument("--start", help="研究样本起始日，配合 --archive 与 --universe 使用")
    p.add_argument(
        "--refresh",
        action="append",
        default=[],
        help="重新下载指定的归档文件，可重复传入",
    )
    p.add_argument("--universe", nargs="+", help="history 的候选股票代码，另含 SPY")
    p.add_argument(
        "--archive", action="store_true", help="从已核验的长期行情生成可撮合的研究子集"
    )
    p.add_argument("--local", type=Path)
    p.add_argument("--offline", action="store_true")
    p.add_argument("--epochs", type=int, default=5)
    from .learning import NETWORKS
    p.add_argument("--network", choices=NETWORKS, help="八周期模型的时序候选，auto 按验证损失选择")
    p.add_argument("--window", type=int, default=60, help="时序输入交易日数")
    p.add_argument("--band-bp", type=int, default=12, help="震荡区间下限，基点")
    p.add_argument("--key")
    p.add_argument("--run")
    args = p.parse_args()
    jobs.check_mode()
    if args.start and not args.archive:
        p.error("--start 需要 --archive")
    if args.archive:
        if args.local or args.op not in ("research", "enqueue", "collect"):
            p.error("--archive 仅适用于不指定 --local 的采集或训练")
        from .history import research_inputs
        if args.op != "collect":
            from .center_rights import archive
            archive("factor", "training", "validation", "backtest")

        args.local = research_inputs(jobs.data_root(), args.universe, args.start)
    if args.op == "history":
        from .history import history

        info = history(jobs.data_root(), args.as_of, args.offline, args.refresh, args.universe)
        print(
            json.dumps(
                {
                    k: info[k]
                    for k in ("snapshot", "expected_sessions", "index", "members")
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    if args.op == "check-worker":
        import math
        stamp = load(jobs.data_root() / "worker.json")["time"]
        now = time.time()
        if type(stamp) not in (int, float) or not math.isfinite(stamp) or not 0 <= stamp <= now:
            raise RuntimeError("任务心跳时钟异常")
        if now - stamp > 90:
            with jobs.connect() as db:
                if not jobs.sql(
                    db,
                    "SELECT 1 FROM jobs WHERE state='running' AND lease>?",
                    (time.time(),),
                ).fetchone():
                    raise RuntimeError("任务进程失去心跳")
        return
    if args.op == "migrate" or (
        args.op != "verify" and not os.environ.get("AFQ_DB_HOST")
    ):
        jobs.migrate()
    if args.op == "migrate":
        return
    if args.op == "worker":
        jobs.worker()
    if args.op == "doctor":
        from .execution import CORE
        import polars
        import duckdb
        import torch
        import pyarrow
        import lightgbm

        print(
            "AFQ ready | live=false |",
            jobs.data_root(),
            "rust:",
            bool(CORE),
            "torch:",
            torch.__version__,
            "polars:",
            polars.__version__,
            "duckdb:",
            duckdb.__version__,
            "pyarrow:",
            pyarrow.__version__,
            "lightgbm:",
            lightgbm.__version__,
        )
        return
    if args.op == "status":
        print(json.dumps(jobs.jobs(), indent=2, ensure_ascii=False))
        return
    if args.op == "collect":
        _, meta = snapshot(jobs.data_root(), args.local, args.offline)
        print(json.dumps(meta, indent=2, ensure_ascii=False))
        return
    if args.op == "verify":
        report = jobs.sealed_report(args.run or "", readonly=True)
        print("OK", report["run_id"], report["gate"])
        return
    jid = jobs.submit(
        args.key or uuid4().hex,
        args.epochs,
        args.offline,
        str(args.local.resolve()) if args.local else None,
        network=args.network,
        window=args.window,
        band_bp=args.band_bp,
    )
    print(jid, flush=True)
    if args.op == "enqueue":
        return
    jobs.run_one(jid)
    result = jobs.jobs(jid)[0]
    if result["state"] != "done":
        raise RuntimeError(result["note"])
    report = jobs.sealed_report(result["run_id"])
    print(
        json.dumps(
            {
                key: report[key]
                for key in (
                    "run_id",
                    "gate",
                    "interval",
                    "diagnostics",
                    "runtime_seconds",
                )
            },
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
