"""Reconcile yearly strategy attribution against the sealed daily account curves."""

from collections import Counter

import numpy as np

from .data import load


def period(section, root, phase):
    dates = section["dates"]
    strategies = section["strategies"]
    p = strategies["ensemble"]
    nav = np.asarray(p["nav"], dtype=float)
    equal = strategies["equal"]
    benchmark = np.asarray(equal["nav"], dtype=float)
    if (
        len(dates) != len(nav)
        or len(benchmark) != len(nav)
        or not np.isfinite([nav, benchmark]).all()
        or min(nav.min(), benchmark.min()) <= 0
    ):
        raise ValueError("净值数据不完整")
    comparable = bool(equal["metrics"]["trades"])
    high = np.maximum.accumulate(nav)
    dd = 1 - nav / high
    bottom = int(dd.argmax())
    peak = int(np.flatnonzero(nav[: bottom + 1] == high[bottom])[-1])
    recovered = np.flatnonzero(nav[bottom:] >= high[bottom])
    end = bottom + int(recovered[0]) if recovered.size else None
    active = np.diff(nav) / nav[:-1] - np.diff(benchmark) / benchmark[:-1]
    te = (
        float(np.std(active, ddof=1) * np.sqrt(252))
        if comparable and len(active) > 1
        else None
    )
    years = {}
    for i, d in enumerate(dates):
        years.setdefault(d[:4], []).append(i)
    ledger = load(root / f"{phase}-ensemble.json")
    annual = []
    for year, counts in years.items():
        a = max(counts[0] - 1, 0)
        b = counts[-1]
        fills = [
            e for e in ledger["events"] if e["day"][:4] == year and e.get("quantity")
        ]
        ret = float(nav[b] / nav[a] - 1)
        base = float(benchmark[b] / benchmark[a] - 1) if comparable else None
        annual.append(
            dict(
                year=year,
                first=dates[counts[0]],
                last=dates[b],
                net=ret,
                equal=base,
                excess=ret - base if comparable else None,
                trades=len(fills),
                costs_usd=sum(e["fee_cents"] + e["impact_cents"] for e in fills) / 100,
            )
        )
    if (
        not np.isclose(
            np.prod([1 + r["net"] for r in annual]) - 1,
            p["metrics"]["net_return"],
            atol=1e-9,
        )
        or sum(r["trades"] for r in annual) != p["metrics"]["trades"]
        or not np.isclose(
            sum(r["costs_usd"] for r in annual),
            p["metrics"]["fee_usd"] + p["metrics"]["impact_usd"],
            atol=1e-6,
        )
    ):
        raise ValueError("分年汇总与封存账本不一致")
    unavailable = {}
    for key in ("spy", "equal"):
        if not strategies[key]["metrics"]["trades"]:
            rows = load(root / f"{phase}-{key}.json")["events"]
            unavailable[key] = sorted(
                {e.get("reason", "") for e in rows if e.get("reason")}
            ) or ["区间内未建仓"]
    return dict(
        annual=annual,
        unavailable=unavailable,
        rejections=dict(
            Counter(e["reason"] for e in ledger["events"] if e["status"] == "rejected")
        ),
        peak=dates[peak],
        trough=dates[bottom],
        recovered=dates[end] if end is not None else None,
        underwater=(end if end is not None else len(nav) - 1) - peak,
        tracking_error=te,
        information_ratio=float(active.mean() * 252 / te)
        if te and te > 1e-12
        else None,
    )
