"""Replay a local, research-authorized archive in an isolated, new SQLite directory."""

import argparse
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CUBLAS_WORKSPACE_CONFIG", ":4096:8")
from afq import jobs, data, automation, feeds, forward, trials
import torch


def run(args):
    if os.getenv("AFQ_DB_HOST") or not torch.cuda.is_available():
        raise RuntimeError("需独立 SQLite 和可用的 CUDA 环境")
    raw, meta = data.reopen(jobs.ROOT, args.snapshot)
    if not meta.get("point_in_time") or trials.protected(meta["start"], meta["end"]):
        raise ValueError("快照缺少历史成分或存在受保护的影子日期")
    days = raw.date.drop_duplicates().sort_values().tail(5).tolist()
    dest = args.output.resolve()
    dest.mkdir(parents=True, exist_ok=False)
    os.environ.update(AFQ_DATA_DIR=str(dest), AFQ_TRAIN_DEVICE="cuda", AFQ_MODE="paper")
    jobs.ROOT = dest
    jobs.migrate()
    path = dest / "research-inputs" / args.snapshot / "prefix.parquet"
    path.parent.mkdir(parents=True)
    raw[raw.date < days[0]].to_parquet(path, index=False)
    _, seed = data.snapshot(dest, path, True)
    source = "replay-" + args.snapshot
    data.save(
        dest / "source.json",
        dict(
            source=meta,
            seed=seed["snapshot"],
            days=[str(d.date()) for d in days],
            epochs=args.epochs,
            device=torch.cuda.get_device_name(),
            torch=str(torch.__version__),
            cuda=torch.version.cuda,
            created=data.utc(),
            independent=False,
        ),
    )
    automation.start(seed["snapshot"], source, args.epochs, 5)
    for stage in range(2):
        automation.tick()
        status = automation.status()
        print("schedule", stage, status["note"], status.get("trigger"), flush=True)
        if not status.get("job") or status["training"]["state"] != "queued":
            raise RuntimeError("训练未进入队列")
        started = time.perf_counter()
        jobs.run_one(status["job"])
        rec = jobs.jobs(status["job"])[0]
        rid = rec["run_id"]
        report = jobs.sealed_report(rid)
        if not all(m["resources"]["device"] == "cuda" for m in report["models"]):
            raise RuntimeError("未完成 GPU 实验")
        print("review", rid, report["gate"], time.perf_counter() - started, flush=True)
        automation.tick()
        state = automation.status()
        if (state.get("challenger") if stage else state.get("run")) != rid:
            raise ValueError(state["note"])
        if stage == 0:
            for day in days:
                payload = (
                    raw[raw.date == day]
                    .to_csv(index=False, float_format="%.17g", lineterminator="\n")
                    .encode()
                )
                feeds.publish(
                    payload,
                    str(day.date()),
                    source,
                    archive=dict(snapshot=args.snapshot, sha256=meta["sha256"]),
                )
                automation.tick()
                status = automation.status()
                print("feedback", day, status["note"], flush=True)
                if status["day"] != str(day.date()):
                    raise ValueError(status["note"])
    with jobs.connect() as db:
        counts = [
            dict(row)
            for row in jobs.sql(
                db,
                "SELECT horizon,count(*) AS n FROM path_actuals GROUP BY horizon ORDER BY horizon",
            )
        ]
    first = forward.status(state["run"])
    if first["forward_days"] or first["qualified_days"] or not counts:
        raise RuntimeError("历史回放资格或到期反馈错误")
    automation.control(state["version"], "pause")
    data.save(
        dest / "evolution.json",
        dict(
            parent=state["run"],
            challenger=rid,
            feedback=counts,
            original=first,
            evolution=state["last_evolution"],
            trigger=state["trigger"],
            finished=data.utc(),
        ),
    )
    print("finished", counts, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("snapshot")
    parser.add_argument("output", type=Path)
    parser.add_argument("--epochs", type=int, default=3)
    run(parser.parse_args())
