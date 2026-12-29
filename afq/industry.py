"""Second frozen exploratory study on pre-2015 issuer SIC cohorts and class collapse."""

from __future__ import annotations

import argparse
import platform
from pathlib import Path

import numpy as np
import pandas as pd
import torch

from . import direction, dynamic_data
from .data import digest, load, save, utc
from .history import checksum

HASH = "714f922c7f5dc7b57a9833aa14a78964231c92a40e24fb321cdef9fa31212178"


def register(directory, parent, source):
    content = source.read_bytes().replace(b"\r\n", b"\n")
    if digest(content) != HASH:
        raise ValueError("行业对照协议不一致")
    direction.protocol(parent)
    prior = checksum(parent / "checksums.json")
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "protocol.json").write_bytes(content)
    save(
        directory / "registration.json",
        dict(registered=utc(), sha256=HASH, parent=prior, holdout_reserved=False),
    )


def cohort(spec, p, m):
    groups = np.full(m.y.shape, -1, dtype=np.int16)
    for symbol, sic, day, _ in spec["sic"]:
        j = p.symbols.index(symbol)
        if day >= spec["dates"][0] or (groups[:, j] != -1).any():
            raise ValueError("行业分类不是基期已知的唯一映射")
        groups[:, j] = int(sic)
    x, y, use = direction.neutral(m.x, m.y, m.pool(), groups, minimum=2)
    control = np.where(np.isfinite(y), m.y, np.nan)
    return dict(absolute=(m.x, control, use), neutral=(x, y, use))


def run(folder, parent, verify=False):
    marker = load(folder / "registration.json")
    if (
        marker["sha256"] != HASH
        or checksum(folder / "protocol.json") != HASH
        or marker["parent"] != checksum(parent / "checksums.json")
    ):
        raise ValueError("预登记或前一轮证据发生变化")
    spec = load(folder / "protocol.json")
    base = direction.protocol(parent)
    if spec["parent"] != direction.SPEC_HASH or spec["dates"] != base["dates"]:
        raise ValueError("时期与原方案不符")
    prior = parent / "results/summary.json"
    if checksum(prior) != load(parent / "checksums.json")["summary.json"]:
        raise ValueError("前一轮指标未通过校验")
    out = folder / "results"
    torch.set_num_threads(2)
    if verify:
        direction.verify_files(out)
    else:
        out.mkdir(exist_ok=False)
        save(
            out / "runtime.json",
            dict(
                start=utc(),
                python=platform.python_version(),
                torch=torch.__version__,
                numpy=np.__version__,
                pandas=pd.__version__,
                source={
                    x.name: checksum(x)
                    for x in sorted(Path(__file__).parent.glob("*.py"))
                },
            ),
        )
    p, m, _, _, fixed = direction.source(base)
    branches = cohort(spec, p, m)
    variants = {}

    def fit(name, method, data, seq=False):
        x, y, use = data
        names, axis = fixed[3:] if seq else (list(dynamic_data.FEATURES), p.symbols)
        _, stats = direction.fit_variant(
            out / name,
            method,
            x,
            np.where(np.abs(y) <= 1e-12, 0.0, y),
            use,
            p.dates,
            axis,
            names,
            seq,
            verify,
        )
        variants[name] = stats
        print(name, stats["count"], stats["auc"], stats["passes_all_folds"], flush=True)

    for group, batch in branches.items():
        for method in ("logistic", "single", "multi"):
            fit("sic-cohort-" + group + "-" + method, method, batch)
    fit("tcn12-balanced", "balanced", fixed[:3], True)
    row = load(prior)["variants"]["tcn12-single"]
    if row["count"] != variants["tcn12-balanced"]["count"]:
        raise ValueError("TCN 对照分母变化")
    result = dict(
        protocol=spec["protocol"],
        sha256=HASH,
        dates=spec["dates"],
        sic=spec["sic"],
        historical_independent=False,
        admitted=False,
        variants=variants,
        prior_tcn=row,
    )
    if verify:
        if result != load(out / "summary.json"):
            raise ValueError("行业对照复算未通过")
    else:
        save(out / "summary.json", result)
        save(folder / "checksums.json", direction.inventory(out))
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("directory", type=Path)
    cli.add_argument("parent", type=Path)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--register", type=Path)
    mode.add_argument("--verify", action="store_true")
    args = cli.parse_args()
    if args.register:
        register(args.directory, args.parent, args.register)
    else:
        run(args.directory, args.parent, args.verify)
        print("verified" if args.verify else "finished")
