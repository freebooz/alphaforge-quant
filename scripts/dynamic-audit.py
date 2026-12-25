"""Read-only mask, path and cash verification independent of fit, order and replay code."""

from collections import defaultdict
from pathlib import Path
import argparse
import sys

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from afq.data import load
from afq.dynamic import read_summary
from afq.dynamic_data import archive
from afq.history import checksum


def require(condition, label):
    if not condition:
        raise ValueError(label)


def verify_files(folder):
    summary = read_summary(folder)
    manifest = folder / "checksums.json"
    require(checksum(manifest) == summary["artifacts_sha256"], "清单不一致")
    checks = load(manifest)
    for name, sha in checks.items():
        path = (folder / name).resolve()
        require(path.is_relative_to(folder.resolve()) and checksum(path) == sha, name)
    return summary, checks


def masks(folder, p):
    """Reconstruct eligibility from trailing valid-day counts, not feature outputs."""
    shape = p.member.shape
    valid = p.observed & ~p.halted
    for values in (p.opening, p.high, p.low, p.close, p.volume, p.split):
        valid &= np.isfinite(values) & (values > 0)
    valid &= (
        (p.split == np.floor(p.split))
        & np.isfinite(p.dividend)
        & (p.dividend >= 0)
        & (p.opening <= p.high)
        & (p.opening >= p.low)
        & (p.close <= p.high)
        & (p.close >= p.low)
    )
    counts = np.vstack([np.zeros(shape[1], dtype=int), valid.cumsum(0)])
    path = np.zeros(shape, dtype=bool)
    path[:-20] = (counts[21:] - counts[1:-20]) == 20
    warm = np.zeros(shape, dtype=bool)
    warm[60:] = (counts[61:] - counts[:-61]) == 61
    ranks = np.zeros(shape, dtype=int)
    for i in range(60, len(p.dates)):
        keys = np.flatnonzero(p.member[i] & warm[i])
        dollars = (p.close[i - 19 : i + 1, keys] * p.volume[i - 19 : i + 1, keys]).sum(
            axis=0
        )
        order = keys[np.argsort(-dollars, kind="stable")]
        ranks[i, order] = np.arange(1, len(order) + 1)
    checks = dict(
        valid=valid,
        member=p.member,
        observed=p.observed,
        halted=p.halted,
        warm=warm,
        liquidity_rank=ranks,
        label_observed=path,
        predict=ranks > 0,
        can_buy=ranks > 0,
        can_sell=valid,
        train=(ranks > 0) & path,
    )
    offset = 0
    for block in pq.ParquetFile(folder / "masks.parquet").iter_batches(
        batch_size=128 * len(p.symbols)
    ):
        data = block.to_pandas()
        n = len(data) // len(p.symbols)
        ix = slice(offset, offset + n)
        np.testing.assert_array_equal(data.symbol.to_numpy(), np.tile(p.symbols, n))
        np.testing.assert_array_equal(
            data.date.to_numpy(), np.repeat(p.dates[ix].to_numpy(), len(p.symbols))
        )
        for key, ref in checks.items():
            np.testing.assert_array_equal(
                data[key].to_numpy(), ref[ix].ravel(), err_msg=key
            )
        offset += n
    require(offset == len(p.dates), "掩码缺失")
    return ranks, path


def labels(p, ranks, path, folder, size):
    pred = pd.read_parquet(folder / size / "predictions.parquet")
    first = len(p.dates) - 882
    allowed = (ranks > 0) & (ranks <= (len(p.symbols) if size == "all" else int(size)))
    i, j = np.nonzero(allowed[first:])
    i += first
    np.testing.assert_array_equal(pred.date.to_numpy(), p.dates.take(i).to_numpy())
    np.testing.assert_array_equal(
        pred.ticker.to_numpy(), pd.Index(p.symbols).take(j).to_numpy()
    )
    ready = path[i, j]
    np.testing.assert_array_equal(np.isfinite(pred.outcome), ready)
    a, b = i[ready], j[ready]
    wealth = p.close[a + 1, b] / p.opening[a + 1, b]
    for lag in range(2, 21):
        t = a + lag
        wealth *= ((p.close[t, b] + p.dividend[t, b]) * p.split[t, b]) / p.close[
            t - 1, b
        ]
    np.testing.assert_allclose(
        pred.outcome.to_numpy()[ready], wealth - 1, rtol=1e-10, atol=1e-10
    )
    if load(folder / "protocol.json").get("return_zero_atol") == 1e-12:
        realized = wealth - 1
        realized[np.abs(realized) <= 1e-12] = 0.0
        np.testing.assert_array_equal(
            np.sign(pred.outcome.to_numpy()[ready]), np.sign(realized)
        )
    for k in range(4):
        meta = load(folder / size / f"fold-{k + 1}.json")
        train_stop = first + k * 252 - 20
        require(
            meta["samples"] == int((allowed[:train_stop] & path[:train_stop]).sum())
            and meta["last_label"] < meta["first_test"],
            "训练边界错误",
        )
    return allowed, len(pred), len(wealth)


def cash(p, permitted, book, protocol):
    """Rebuild cash and NAV with integer cents, including only actual fill reports."""
    events = defaultdict(list)
    fills = set()
    for r in book["events"]:
        if r.get("quantity"):
            events[r["day"]].append(r)
    balance = protocol["capital_cents"]
    quantity = np.zeros(len(p.symbols), dtype=np.int64)
    fees = unpaid = 0
    peak = balance
    frozen = False
    max_dd = 0
    for date, reported in zip(book["dates"], book["nav_cents"], strict=True):
        i = p.dates.get_loc(date)
        for j in np.flatnonzero(quantity):
            quantity[j] *= int(p.split[i, j])
            unpaid += round(int(quantity[j]) * (p.dividend[i, j] * 100))
        for r in events[date]:
            require(r["id"] not in fills, "重复成交")
            fills.add(r["id"])
            previous = p.dates[i - 1]
            require(
                r["decision"] == str(previous.date())
                and previous.month != p.dates[i].month,
                "跨日委托时间",
            )
            j = p.symbols.index(r["symbol"])
            q = r["quantity"]
            opening = round(p.opening[i, j] * 100)
            impact = (opening * protocol["cost_bp"] + 9999) // 10000
            price = opening + (impact if q > 0 else -impact)
            require(
                r["price_cents"] == price and r["fee_cents"] == protocol["fee_cents"],
                "成交成本",
            )
            balance -= q * price + protocol["fee_cents"]
            fees += protocol["fee_cents"]
            quantity[j] += q
            require(
                quantity[j] >= 0 and balance == r["cash_cents"] and balance >= 0,
                "余额或持仓",
            )
            if q > 0:
                require(
                    not frozen and permitted[i - 1, j] and p.member[i, j],
                    "禁止新增风险",
                )
                held = np.flatnonzero(quantity)
                holdings = (
                    np.rint(p.opening[i, held] * 100).astype(int) * quantity[held]
                )
                total = balance + unpaid + holdings.sum()
                require(
                    holdings.max() <= protocol["single_cap"] * total
                    and holdings.sum() <= protocol["gross_cap"] * total,
                    "新增敞口越限",
                )
        held = np.flatnonzero(quantity)
        value = balance + unpaid + int(np.rint(p.close[i, held] * 100) @ quantity[held])
        require(value == reported, "净值手算不符")
        peak = max(peak, value)
        max_dd = max(max_dd, 1 - value / peak)
        frozen |= max_dd >= protocol["freeze"]
    require(
        fees == book["fees_cents"]
        and balance == book["cash_cents"]
        and unpaid == book["receivable_cents"]
        and len(fills) == book["trades"]
        and frozen == book["frozen"]
        and book["positions"]
        == {p.symbols[j]: int(quantity[j]) for j in np.flatnonzero(quantity)},
        "期末账户",
    )
    if book["complete"]:
        require(
            book["net_return"] == book["nav_cents"][-1] / protocol["capital_cents"] - 1
            and book["max_drawdown"] == max_dd,
            "收益或回撤不一致",
        )
    else:
        require(
            book["net_return"] is None
            and book["max_drawdown"] is None
            and book["blocked"],
            "不完整账本",
        )
    return len(fills), len(book["dates"])


def audit(root, folder, compare=None):
    result, files = verify_files(folder)
    protocol = load(folder / "protocol.json")
    require(result["snapshot"] == protocol["snapshot"], "快照不一致")
    p = archive(root, load(root / "history" / result["snapshot"] / "manifest.json"))
    ranks, ready = masks(folder, p)
    count_fills = count_days = count_obs = count_preds = 0
    for row in result["pools"]:
        size = row["size"]
        permitted, n, labels_n = labels(p, ranks, ready, folder, size)
        count_preds += n
        count_obs += labels_n
        for period in ("backtest", "paper"):
            for model in ("ridge", "equal"):
                book = load(folder / size / f"{period}-{model}.json")
                fills, days = cash(p, permitted, book, protocol)
                count_fills += fills
                count_days += days
    print(
        "PASS",
        len(files),
        "files",
        ranks.size,
        "cells",
        count_preds,
        "predictions",
        count_obs,
        "mature labels",
        count_days,
        "ledger-days",
        count_fills,
        "fills",
    )
    if compare:
        _, other = verify_files(compare)
        compared = 0
        for name, sha in files.items():
            if name == "protocol.json" or name.endswith("/result.json"):
                continue
            require(other[name] == sha, f"跨进程证据不同 {name}")
            compared += 1
        print(
            "Identical across runs",
            compared,
            "data, model, prediction and account files",
        )


if __name__ == "__main__":
    q = argparse.ArgumentParser()
    q.add_argument("root", type=Path)
    q.add_argument("folder", type=Path)
    q.add_argument("--compare", type=Path)
    options = q.parse_args()
    audit(options.root, options.folder, options.compare)
