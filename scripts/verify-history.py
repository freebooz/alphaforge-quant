"""Run the acceptance matrix on an existing authorized archive. No network access."""

import os
from pathlib import Path
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import duckdb
import numpy as np
import pandas as pd

from afq import jobs, resources, trials
from afq.data import digest, load, save, utc
from afq.backtest_data import (
    Config,
    NAMES,
    AI,
    STRESS,
    code_id,
    catalog,
    prepare,
    forecast,
    universe,
    checksum,
    rules,
)
from afq.backtest_engine import Account, signals, NATIVE
from afq.backtest_analysis import bounds, summarize, review


def verify():
    start = time.perf_counter()
    cpu = resources.cpu_seconds()
    samples = []
    stop = threading.Event()

    def sample():
        a, b = start, cpu
        while not stop.wait(0.25):
            x, y = time.perf_counter(), resources.cpu_seconds()
            if y is None or b is None:
                return
            samples.append((resources.resident_mb(), (y - b) / (x - a)))
            a, b = x, y

    threading.Thread(target=sample, daemon=True).start()
    m, counts, today, last = catalog(jobs.ROOT)
    replay = os.getenv("AFQ_REPLAY_EVIDENCE")
    output = Path(os.getenv("AFQ_EVIDENCE", ".dev/hist-bench/evidence.json"))
    original = None
    if replay:
        if Path(replay).resolve() == output.resolve():
            raise ValueError("复核结果必须另存，禁止覆盖原始证据")
        original = load(Path(replay))
        if original["snapshot"] != m["snapshot"] or original["code"] != code_id():
            raise ValueError("原实验数据或代码版本不同，无法按原口径复核")
        as_of = pd.Timestamp(original["today"]).date()
        if as_of > today or not original["through"] < str(as_of):
            raise ValueError("原实验时点超出已完成的交易日期")
        today, last = as_of, original["through"]
    if trials.protected(counts.index[0], last):
        raise ValueError("归档与保留期重叠")
    src = jobs.ROOT / "raw/history" / m["raw_cache"] / "prices.parquet"
    begin = time.perf_counter()
    if checksum(src) != m["sources"]["prices.parquet"]["sha256"]:
        raise ValueError("归档校验失败")
    speed = src.stat().st_size / 1048576 / (time.perf_counter() - begin)
    first = counts[counts.ohlcv > 0].index[0]
    plan = dict(first_ohlcv=first, dataset=m["snapshot"], available=[first, last])
    prep = time.perf_counter()
    t = prepare(jobs.ROOT, plan)
    prep = time.perf_counter() - prep
    long_start = str((pd.Timestamp(today) - pd.DateOffset(years=50)).date())
    with duckdb.connect() as db:
        db.from_parquet(str(src)).create_view("prices")
        price = db.execute(
            """select date,close,source,volume from prices where ticker='IBM' and date between ? and ?
                             and close>0 order by date""",
            [long_start, last],
        ).df()
    archive = jobs.ROOT / "history" / m["snapshot"]
    spx = archive / "SPX.csv"
    if checksum(spx) != m["checksums"][spx.name]:
        raise ValueError("指数版本错误")
    source_index = pd.read_csv(spx, index_col="date")
    index = source_index.loc[long_start:last]
    report = dict(
        created=utc(),
        snapshot=m["snapshot"],
        today=str(today),
        through=last,
        first=first,
        strategy_version=rules.VERSION,
        code=code_id(),
        bars_per_second=float(t.valid.sum() / prep),
        load_and_features_seconds=prep,
        native=hasattr(NATIVE, "historical_match"),
        sessions=len(t.days),
        symbols=len(t.p.symbols) - 1,
        eligible_stocks=int(t.eligible.any(axis=0).sum()),
        eligible=int(t.eligible.sum()),
        bars=int(t.valid.sum()),
        archive_days=len(counts),
        members=m["members"]["tickers"],
        observed=m["members"]["observed"],
        full=m["members"]["full_ohlcv"],
        missing=m["members"]["missing"],
        disk_mib_s=speed,
        single_price_only=dict(
            symbol="IBM",
            days=len(price),
            missing_volume=int(price.volume.isna().sum()),
            start=str(price.date.min().date()),
            end=str(price.date.max().date()),
            sources=price.source.value_counts().to_dict(),
        ),
        index_price_only=dict(
            days=len(index),
            start=index.index[0],
            end=index.index[-1],
            change=float(index.close.iloc[-1] / index.close.iloc[0] - 1),
        ),
        preparation_seconds=time.perf_counter() - start,
        ranges={},
    )
    for period in ("1y", "3y", "5y", "10y", "20y", "30y", "50y", "max", "all", "one"):
        stamp = time.perf_counter()
        c = Config(
            period="max" if period in ("all", "one") else period,
            mode="research",
            pool=0 if period == "all" else 100,
            symbol="AAPL" if period == "one" else "",
            strategies=["ma"] if period == "one" else list(NAMES),
        )
        requested = (
            str((pd.Timestamp(today) - pd.DateOffset(years=int(period[:-1]))).date())
            if period.endswith("y")
            else counts.index[0]
        )
        plan["available"][0] = max(first, requested)
        plan["available"][0] = t.days[
            int(np.searchsorted(t.days, plan["available"][0]))
        ]
        a = universe(t, c)
        begin, end = bounds(t, c, a, plan)
        dates = t.days[begin:end]
        prices = source_index.close.reindex(dates)
        if prices.isna().any() or (prices <= 0).any():
            raise ValueError("区间内指数收盘价缺失或无效")
        entry = dict(
            requested=requested,
            actual=[dates[0], dates[-1]],
            stocks=int(a[begin:end].any(axis=0).sum()),
            pool=c.pool,
            sessions=end - begin,
            parameters=c.model_dump(),
            spx_price_only=dict(
                change=float(prices.iloc[-1] / prices.iloc[0] - 1),
                max_drawdown=float((1 - prices / prices.cummax()).max()),
            ),
            strategies={},
        )
        report["ranges"][period] = entry
        if period == "max" and entry["actual"] == report["ranges"]["50y"]["actual"]:
            entry["reuse"] = "50y"
            entry["parameters"]["stress"] = report["ranges"]["50y"]["parameters"][
                "stress"
            ]
            continue
        stamp1 = time.perf_counter()
        folds, pred = (
            forecast(t, c, a, begin, end) if AI.intersection(c.strategies) else ([], {})
        )
        entry.update(
            prediction_seconds=time.perf_counter() - stamp1,
            models=len(folds),
            forecasts=sum(len(mu) for _, mu, _ in pred.values()),
            windows=[{k: v for k, v in f.items() if k != "model"} for f in folds],
        )
        s = signals(t, c, a, pred, begin, end)
        scenarios = ["base"] + (list(STRESS) if period in ("1y", "5y") else ["double"])
        entry["parameters"]["stress"] = scenarios[1:]
        totals = []

        def execute(pair):
            name, case = pair
            acc = Account(t, c, name, case).run(begin, end, s, lambda: None)
            totals.append((acc.stats["events"], acc.serial, acc.stats["fills"]))
            metrics = summarize(acc, dates, folds)
            if case == "base":
                metrics["fingerprint"] = digest(rules.encode(metrics).encode())
                for key in ("nav", "exposure", "monthly", "contribution"):
                    metrics.pop(key)
            return name, case, metrics

        stamp2 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=2) as worker:
            for name, case, row in worker.map(
                execute, [(name, case) for case in scenarios for name in c.strategies]
            ):
                if case == "base":
                    entry["strategies"][name] = row | dict(stress={})
                else:
                    entry["strategies"][name]["stress"][case] = row
        entry["execution_seconds"] = time.perf_counter() - stamp2
        entry["totals"] = dict(
            zip(("events", "orders", "fills"), np.sum(totals, axis=0).tolist())
        )
        entry["rates"] = {
            k: n / entry["execution_seconds"] for k, n in entry["totals"].items()
        }
        if period in ("1y", "5y"):
            entry["sensitivity"] = {}
            for top in (8, 10, 12):
                cfg = c.model_copy(update={"top": top})
                revised = signals(t, cfg, a, pred, begin, end)
                entry["sensitivity"][str(top)] = {
                    name: summarize(
                        Account(t, cfg, name, "parameter").run(
                            begin, end, revised, lambda: None
                        ),
                        dates,
                        [],
                    )
                    for name in ("momentum", "multi", "blend")
                }
        if period == "1y":
            entry["repeat"] = (
                execute(("blend", "base"))[2]["fingerprint"]
                == entry["strategies"]["blend"]["fingerprint"]
            )
        entry["review"] = review(entry["strategies"])
        entry["seconds"] = time.perf_counter() - stamp
        save(output, report)
        print(
            period,
            entry["actual"],
            entry["stocks"],
            round(entry["seconds"], 2),
            flush=True,
        )
    stop.set()
    elapsed = time.perf_counter() - start
    if original:
        for key, entry in report["ranges"].items():
            for field in (
                "actual",
                "parameters",
                "windows",
                "strategies",
                "spx_price_only",
                "reuse",
                "sensitivity",
                "review",
            ):
                if entry.get(field) != original["ranges"][key].get(field):
                    raise ValueError(f"复核不一致 {key} {field}")
        report["verified_against"] = checksum(Path(replay))
    executed = [v for v in report["ranges"].values() if "totals" in v]
    execution_seconds = sum(v["execution_seconds"] for v in executed)
    report.update(
        elapsed=elapsed,
        execution_seconds=execution_seconds,
        execution_rates={
            k: sum(v["totals"][k] for v in executed) / execution_seconds
            for k in ("events", "orders", "fills")
        },
        peak_mb=max(x[0] for x in samples),
        mean_cores=resources.elapsed_cpu(cpu) / elapsed,
        peak_cores=max(x[1] for x in samples),
        sampling_seconds=0.25,
        threads=2,
    )
    save(output, report)
    print("completed", elapsed, report["peak_mb"])


if __name__ == "__main__":
    verify()
