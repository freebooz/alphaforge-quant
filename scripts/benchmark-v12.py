"""Measure replay bottlenecks using an existing sealed run. Never write to the source."""

import argparse
import json
import sys
from pathlib import Path
from time import perf_counter

import numpy as np
import pandas as pd
import duckdb
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def bench(fn, n=3):
    samples = []
    for _ in range(n):
        t = perf_counter()
        result = fn()
        samples.append(perf_counter() - t)
    return result, dict(median=float(np.median(samples)), runs=samples)


def main():
    from afq import jobs, data, execution, research
    from afq.policy import TARGET
    from afq.resources import resident_mb

    p = argparse.ArgumentParser()
    p.add_argument("run")
    args = p.parse_args()
    report = jobs.sealed_report(args.run)
    raw, _ = data.reopen(jobs.ROOT, report["snapshot"]["snapshot"])
    stats = {
        "run": args.run,
        "units": "seconds",
        "gpu": torch.cuda.is_available(),
        "rows": len(raw),
    }
    (panel, names, x, y), stats["features"] = bench(lambda: data.features(raw))
    path = jobs.ROOT / "runs" / args.run
    test = report["backtest"]["dates"]
    first = len(x) - 882
    predictions = pd.read_parquet(
        path / "predictions.parquet",
        columns=["model", "decision", "symbol", "ensemble"],
    )
    forecasts = np.full(y.shape, np.nan)
    forecasts[first:-126] = (
        predictions.loc[predictions.model.isin(["fold-1", "fold-2", "fold-3"])]
        .pivot(index="decision", columns="symbol", values="ensemble")[
            report["protocol"]["axis"][:-1]
        ]
        .to_numpy()
    )

    def run():
        return research.replay(
            panel,
            {"ensemble": forecasts},
            first,
            first + len(test) - 1,
            "ensemble",
            target=TARGET,
            exposures=True,
        )

    if not execution.CORE:
        raise RuntimeError("Compiled library required")
    book, stats["hybrid"] = bench(run)
    core = execution.CORE
    try:
        execution.CORE = None
        plain, stats["python"] = bench(run)
    finally:
        execution.CORE = core
    assert plain == book == data.load(path / "backtest-ensemble.json")
    stats["matched_days"] = len(book["nav"])
    stats["matched_trades"] = book["metrics"]["trades"]
    equal = data.load(path / "backtest-equal.json")
    _, stats["bootstrap"] = bench(
        lambda: research.bootstrap(book["nav"], equal["nav"], reps=10000)
    )
    history = (
        jobs.ROOT
        / "history"
        / data.load(jobs.ROOT / "history" / "latest.json")["snapshot"]
        / "members.parquet"
    )
    with duckdb.connect(config={"threads": 2, "memory_limit": "512MB"}) as db:

        def scan():
            return db.execute(
                """select count(*),sum(actual_price and valid_bar)
            from read_parquet(?)""",
                [str(history)],
            ).fetchone()

        stats["archive"], stats["scan"] = bench(scan)
    stats["rss_end_mb"] = resident_mb()
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
