"""Load both sets of TCN weights on a single runtime. Does not fit or select anything."""

import argparse
from pathlib import Path
import json
import sys

import numpy as np
import pandas as pd
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from afq import direction
from afq.data import load


def compare(first, second):
    torch.set_num_threads(2)
    protocol = direction.protocol(first / "01")
    for parent in (first, second):
        for k in ("01", "02"):
            direction.verify_files(parent / k / "results")
        if direction.protocol(parent / "01") != protocol:
            raise ValueError("两端协议不同")
    panel, _, _, _, (x, _, use, _, symbols) = direction.source(protocol)
    start = len(panel.dates) - 756
    report = {}
    for name in ("tcn12-single", "tcn12-multi", "tcn12-balanced"):
        stage = "02" if name.endswith("balanced") else "01"
        roots = [r / stage / "results" / name for r in (first, second)]
        row = []
        for t in range(start, start + 756, 252):
            ix = np.arange(t, t + 252)
            batch, i, j = direction.encode(x, ix, use, True)
            local = []
            for folder in roots:
                frame = pd.read_parquet(folder / "predictions.parquet")
                pred = direction.infer(
                    folder / str(t), batch, name.split("-")[-1], True
                )
                select = frame[frame.date.isin(panel.dates[ix])]
                if not (
                    np.array_equal(select.date, panel.dates[ix[i]])
                    and np.array_equal(select.ticker, np.array(symbols)[j])
                ):
                    raise ValueError("证券或预测日期错位")
                local.append((pred, select.probability.to_numpy()))
            (a, b), (c, d) = local
            meta = [load(folder / str(t) / "fit.json") for folder in roots]
            if not np.array_equal(a, b) or any(
                meta[0][k] != meta[1][k]
                for k in (
                    "dates",
                    "train_counts",
                    "samples",
                    "features",
                    "last_label",
                    "test_start",
                    "test_end",
                )
            ):
                raise ValueError("本地冻结推理或跨平台训练样本复核失败")
            row.append(
                dict(
                    start=meta[0]["test_start"],
                    n=len(a),
                    max_normalization_difference=max(
                        float(np.max(np.abs(np.subtract(meta[0][k], meta[1][k]))))
                        for k in ("mean", "sd")
                    ),
                    max_loss_difference=float(
                        np.max(
                            np.abs(np.subtract(meta[0]["losses"], meta[1]["losses"]))
                        )
                    ),
                    max_imported_probability_difference=float(np.max(np.abs(c - d))),
                    imported_label_changes=int(np.sum((c > 0.5) != (d > 0.5))),
                    retrained_label_changes=int(np.sum((a > 0.5) != (c > 0.5))),
                )
            )
        report[name] = row
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    for key in ("first", "second", "output"):
        cli.add_argument(key, type=Path)
    args = cli.parse_args()
    result = compare(args.first, args.second)
    with args.output.open("x", encoding="utf8") as f:
        json.dump(result, f, indent=2, allow_nan=False)
    for k, v in result.items():
        print(
            k,
            max(r["max_imported_probability_difference"] for r in v),
            sum(r["imported_label_changes"] for r in v),
            sum(r["retrained_label_changes"] for r in v),
        )
