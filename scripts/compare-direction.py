"""Read-only paired audit of the two registered direction studies across runtimes."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import numpy as np
import pandas as pd


def read(file):
    return json.loads(file.read_bytes())


def digest(file):
    with file.open("rb") as handle:
        h = sha256()
        for chunk in iter(lambda: handle.read(1048576), b""):
            h.update(chunk)
        return h.hexdigest()


def verify(folder):
    directory = folder / "results"
    found = {
        f.relative_to(directory).as_posix(): digest(f)
        for f in directory.rglob("*")
        if f.is_file()
    }
    if found != read(folder / "checksums.json"):
        raise ValueError("研究记录与校验清单不符")
    marker = read(folder / "registration.json")
    spec = read(folder / "protocol.json")
    report = read(directory / "summary.json")
    if (
        marker["sha256"] != digest(folder / "protocol.json")
        or report["sha256"] != marker["sha256"]
        or spec["dates"] != report["dates"]
        or spec["promotion_allowed"]
        or report["admitted"]
        or report["historical_independent"]
    ):
        raise ValueError("登记与结果不匹配")
    return report, marker, read(directory / "runtime.json")


def compare(folder, other):
    result = {}
    for stage in ("01", "02"):
        a, b = folder / stage, other / stage
        first, m1, rt1 = verify(a)
        second, m2, rt2 = verify(b)
        if (
            first["sha256"] != second["sha256"]
            or first["variants"].keys() != second["variants"].keys()
            or rt1["source"] != rt2["source"]
            or len(first["variants"]) != (11 if stage == "01" else 7)
        ):
            raise ValueError("复现实验代码或方案不一致")
        if stage == "02" and any(
            read(path / "02/registration.json")["parent"]
            != digest(path / "01/checksums.json")
            for path in (folder, other)
        ):
            raise ValueError("父研究摘要不符")
        record = dict(
            protocol=first["protocol"],
            sha256=first["sha256"],
            first_registration=m1,
            second_registration=m2,
            first_runtime=rt1,
            second_runtime=rt2,
            dates=first["dates"],
            first_checksums=digest(a / "checksums.json"),
            second_checksums=digest(b / "checksums.json"),
            variants={},
        )
        for key, x in first["variants"].items():
            y = second["variants"][key]
            frames = [
                pd.read_parquet(path / "results" / key / "predictions.parquet")
                for path in (a, b)
            ]
            left, right = frames
            for f in frames:
                if (
                    f.duplicated(["date", "ticker"]).any()
                    or not f.probability.between(0, 1).all()
                ):
                    raise ValueError("预测主键或概率不符")
                if (
                    f.date.min() != pd.Timestamp(first["dates"][1])
                    or f.date.max() != pd.Timestamp(first["dates"][-1])
                    or f.date.nunique() != 756
                    or f.loc[f.date.isin(f.date.unique()[-20:]), "outcome"]
                    .notna()
                    .any()
                ):
                    raise ValueError("越过协议边界或出现未成熟标签")
            # Retain the measured discrepancy even below the registered 1e-12
            # float floor. Membership, maturity and binary outcomes must be exact.
            if not left[["date", "ticker"]].equals(right[["date", "ticker"]]):
                raise ValueError("日期或证券键不同")
            if not left.outcome.isna().equals(right.outcome.isna()) or not (
                left.outcome > 0
            ).equals(right.outcome > 0):
                raise ValueError("两端的成熟性或实际方向不一致")
            max_gap = float((left.outcome - right.outcome).abs().max())
            if not 0 <= max_gap <= 1e-12:
                raise ValueError("标签差距超出冻结的舍入界限")
            n = int(left.outcome.notna().sum())
            if n != x["count"] or n != y["count"]:
                raise ValueError("可评价数量不一致")
            diff = np.abs(left.probability - right.probability)
            record["variants"][key] = dict(
                first=x,
                second=y,
                observations=n,
                forecasts=len(left),
                max_outcome_difference=max_gap,
                mature_disagreements=int(
                    (
                        ((left.probability > 0.5) != (right.probability > 0.5))
                        & left.outcome.notna()
                    ).sum()
                ),
                auc_difference=y["auc"] - x["auc"],
                max_probability_difference=float(diff.max()),
                mean_probability_difference=float(diff.mean()),
                label_disagreements=int(
                    ((left.probability > 0.5) != (right.probability > 0.5)).sum()
                ),
                identical_ledger=(
                    read(a / "results" / key / "ledger.json")
                    == read(b / "results" / key / "ledger.json")
                )
                if "ledger" in x
                else None,
                same_verdict=x["passes_all_folds"] == y["passes_all_folds"],
            )
        result[stage] = record
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    for name in ("first", "second", "output"):
        cli.add_argument(name, type=Path)
    args = cli.parse_args()
    data = compare(args.first, args.second)
    with args.output.open("x", encoding="utf8") as f:
        json.dump(data, f, allow_nan=False, indent=2, ensure_ascii=False)
    for group in data.values():
        cases = list(group["variants"].values())
        print(
            group["protocol"],
            len(cases),
            "same verdict",
            sum(x["same_verdict"] for x in cases),
            "max AUC delta",
            max(abs(x["auc_difference"]) for x in cases),
            "direction flips",
            sum(x["label_disagreements"] for x in cases),
        )
