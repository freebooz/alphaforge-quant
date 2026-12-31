"""Read-only inspection of a separately replayed dynamic study. No model registration."""

import json
import os
from pathlib import Path

import pandas as pd

from . import jobs
from .data import digest, load
from .stability import SPEC, METHODS


def read():
    folder = Path(os.getenv("AFQ_STABILITY_DIR") or jobs.data_root() / "stability")
    seal = folder.with_suffix(".verified.json")
    if not seal.exists():
        return None
    proof = load(seal)
    summary = (folder / "report.json").read_bytes()
    index = (folder / "checksums.json").read_bytes()
    if (
        proof.get("approval") is not False
        or proof.get("independent_process") is not True
        or proof.get("protocol") != SPEC["version"]
        or digest(summary) != proof.get("report_sha256")
        or digest(index) != proof.get("index_sha256")
    ):
        raise ValueError("研究复核凭据不符")
    report = json.loads(summary)
    files = json.loads(index)
    if (
        report["protocol"]["spec"] != SPEC
        or report["admitted"] is not False
        or report["live_trading"] is not False
        or len(report["folds"]) != len(SPEC["folds"])
        or digest(summary) != files["report.json"]
    ):
        raise ValueError("研究版本与封存方案不符")
    for phase in report["phases"].values():
        if phase["mature"] + phase["pending"] + phase["missing"] != phase["predicted"]:
            raise ValueError("样本状态无法对账")
        if set(phase["methods"]) != {*METHODS, "equal"}:
            raise ValueError("种子或对照记录不完整")
    return folder, proof, report, files


def summary():
    result = read()
    if not result:
        return dict(available=False)
    _, proof, report, _ = result
    folds = [
        dict(
            first=f["first_test"],
            last=f["last_test"],
            n=f["train_samples"],
            trained_until=f["last_train_label"],
            calibrated_until=f["last_calibration_label"],
            disagreement=f["seed_disagreement"],
            metrics=f["metrics"]["mean"],
        )
        for f in report["folds"]
    ]
    return dict(
        available=True,
        sha256=proof["report_sha256"],
        checked=proof["checked"],
        folds=folds,
        **{
            k: report[k]
            for k in (
                "protocol",
                "phases",
                "seconds",
                "blocked",
                "unique_symbols",
                "peak_allocated_mib",
            )
        },
    )


def batch(day=None):
    result = read()
    if not result:
        raise ValueError("还没有经过独立核验的动态研究")
    folder, proof, report, files = result
    day = day or report["folds"][-1]["last_test"]
    for number, fold in enumerate(report["folds"], 1):
        if fold["first_test"] <= day <= fold["last_test"]:
            break
    else:
        raise ValueError("日期不在研究窗口内")
    filename = f"fold-{number}/predictions.parquet"
    content = (folder / filename).read_bytes()
    if digest(content) != files[filename]:
        raise ValueError("逐股预测证据校验失败")
    from io import BytesIO

    df = pd.read_parquet(BytesIO(content), filters=[("date", "=", pd.Timestamp(day))])
    if df.empty:
        raise ValueError("当天没有可复核的成分预测")
    if df.symbol.duplicated().any():
        raise ValueError("成分预测重复")
    df = df.sort_values(
        ["mean_return", "symbol"], ascending=[False, True], kind="stable"
    )
    return dict(
        day=day,
        fold=number,
        sha256=proof["report_sha256"],
        rows=json.loads(
            df.drop(columns=["date"]).to_json(orient="records", double_precision=15)
        ),
    )
