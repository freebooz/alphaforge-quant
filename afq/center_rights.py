"""Purpose checks are separate from transport credentials and subscriptions."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone

USES = (
    "free",
    "automated",
    "local",
    "retention",
    "factor",
    "backtest",
    "training",
    "validation",
    "external_ai",
    "commercial",
    "redistribution",
    "paper",
    "risk",
)
CAPABILITIES = {
    "dojo_kline": ("bars", "actions"),
    "monthly_index": ("securities",),
    "baostock_cn": ("bars", "actions"),
    "qlib_csi300": ("securities",),
    "sp500_components": ("securities",),
    "hk_daily_v1": ("bars",),
    "ellendan_cn": ("bars",),
    "sina_cn": ("bars",),
    "tdx_cn": ("bars",),
    "tushare_factors": ("factor",),
    "tushare_cn": ("bars",),
    "tencent_cn": ("bars",),
    "tencent_us": ("bars",),
    "tencent_hk": ("bars",),
    "lean": ("bars",),
    "bls": ("macro",),
    "treasury": ("macro", "environment"),
    "bea": ("macro",),
    "sec": ("fundamentals", "news"),
    "fed": ("news",),
    "nasdaq": ("securities", "actions"),
    "cboe": ("environment", "volume"),
    "alpaca": ("securities", "bars", "realtime", "actions"),
    "alpha": ("securities",),
    "massive": ("bars",),
    "twelve": ("bars",),
    "finnhub": ("news", "realtime"),
    "fmp": ("fundamentals",),
    "fred": ("macro",),
    "alfred": ("macro",),
    "local": ("bars", "securities", "actions"),
    "tiingo": ("bars", "realtime"),
    "crsp": ("securities", "bars", "actions"),
    "yahoo": ("bars",),
    "stooq": ("bars",),
    "market_history": ("bars", "actions"),
}
# Fixed routes with express reuse terms. This never grants rights to another vendor.
PUBLIC = {
    # Fixed historical editions only. No authority over live subscriptions.
    "dojo_kline": (
        "https://huggingface.co/datasets/AlphaDojo/dojo_stock_kline/tree/7cdf5755a23c12e18919151dee7195751c86ddba",
        ("free", "automated", "local", "retention"),
    ),
    "monthly_index": (
        "https://github.com/yfiua/index-constituents/tree/7728b05d34af2e1a59b85777e284387403845dbd",
        ("free", "automated", "local", "retention"),
    ),
    "baostock_cn": (
        "https://www.baostock.com/mainContent?file=localdatafactorInfo.md",
        ("free", "automated", "local", "retention", "factor", "training", "backtest", "validation"),
    ),
    "qlib_csi300": (
        "https://huggingface.co/datasets/joshuaxql/qlib_data",
        ("free", "automated", "local", "retention", "factor", "training", "backtest", "validation"),
    ),
    "sp500_components": (
        "https://github.com/hanshof/sp500_constituents/tree/a91ef88fad5ace83bed1f3452f451247295bcd18",
        ("free", "automated", "local", "retention"),
    ),
    "hk_daily_v1": (
        "https://www.kaggle.com/datasets/eren2222/hongkong-daily-historical-stock-market-2000-2024/versions/1",
        ("free", "automated", "local", "retention", "factor", "training", "backtest", "validation"),
    ),
    "ellendan_cn": (
        "https://huggingface.co/datasets/ellendan/a-share-prices",
        ("free", "automated", "local", "retention", "factor", "training", "backtest", "validation"),
    ),
    "market_history": (
        "https://getmarkethistory.com/docs/can-i/",
        ("free", "automated", "local", "retention", "factor", "training",
         "backtest", "validation"),
    ),
    "bls": (
        "https://www.bls.gov/opub/copyright-information.htm",
        (
            "free",
            "automated",
            "local",
            "retention",
            "factor",
            "training",
            "backtest",
            "validation",
        ),
    ),
    "treasury": (
        "https://home.treasury.gov/interest-rates-data-csv-archive/",
        ("free", "automated", "local", "retention"),
    ),
}
REQUIRED = frozenset({"free", "automated", "local", "retention"})
PLAN = {"tiingo", "crsp", "yahoo", "stooq", "lean"}
UPSTREAM = {"fred": "fred", "alfred": "fred", "local": "mixed-archive"}


def rights(source, now=None):
    """Read server-side operator attestations. Never accept permissions from a job."""
    now = now or datetime.now(timezone.utc)
    reference, uses = PUBLIC.get(source, ("", ()))
    allowed = set(uses)
    expires = None
    try:
        doc = json.loads(os.getenv("AFQ_DATA_GRANTS") or "{}")
        grant = doc.get(source)
        if grant is not None:
            allowed.clear()
            reference = ""
            expires = datetime.fromisoformat(grant["expires"])
            evidence = grant["evidence"]
            if (
                source in CAPABILITIES
                and expires.tzinfo is not None
                and expires > now
                and isinstance(evidence, str)
                and evidence.strip()
                and isinstance(grant["uses"], list)
                and set(grant["uses"]) <= set(USES)
            ):
                allowed = set(grant["uses"])
                reference = "本机授权登记"
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
        allowed.clear()
        reference = ""
    return dict(
        provider=source,
        uses={x: x in allowed for x in USES},
        evidence=reference,
        expires=expires.isoformat() if expires else None,
        collect=source not in PLAN and REQUIRED <= allowed,
        upstream=UPSTREAM.get(source, source),
        assets=CAPABILITIES.get(source, ()),
    )


def require(sources, *purposes):
    if (
        not sources
        or isinstance(sources, str)
        or any(k not in CAPABILITIES for k in sources)
    ):
        raise ValueError("缺少数据来源，禁止业务使用")
    for provider in sorted(set(sources)):
        current = rights(provider)["uses"]
        missing = [
            x
            for x in dict.fromkeys(("local", "retention", *purposes))
            if not current.get(x)
        ]
        if missing:
            raise ValueError(
                "数据用途授权不足 · " + provider + " / " + ", ".join(missing)
            )


def archive(*purposes):
    # Local archive execution uses Yahoo raw units. Other vendors in the
    # coverage inventory are not substitutes for a verified execution feed.
    require(("local", "yahoo"), *purposes)


def archive_download():
    if os.getenv("AFQ_CENTER_ARCHIVE_DOWNLOAD", "0") != "1":
        return False
    try:
        archive("free", "automated")
        return True
    except ValueError:
        return False


def check_manifest(meta, *purposes):
    feed = meta.get("feed") or {}
    lineage = meta.get("dataset") or {}
    files = meta.get("files", {})
    source = meta.get("source") or ""
    known = False
    if (
        source.startswith("SP500-data")
        or "archive" in feed
        or any(isinstance(x, dict) and "archive" in x for x in files.values())
    ):
        archive(*purposes)
        known = True
    if isinstance(lineage, dict) and "center_sources" in lineage:
        if lineage.get("historical_only") and {"paper", "risk"}.intersection(purposes):
            raise ValueError("历史研究快照不能用于持续模拟或风控")
        require(lineage["center_sources"], *purposes)
        known = True
    if feed and "archive" not in feed:
        provider = feed.get("source")
        if not provider or not feed.get("parent"):
            raise ValueError("未登记的日线批次")
        require((provider if provider in CAPABILITIES else "local",), *purposes)
        known = True
    if not known and not (isinstance(lineage, dict) and lineage.get("parent")):
        if source.startswith("QuantConnect LEAN"):
            require(("lean",), *purposes)
        elif source.startswith(("本地导入", "用户登记")) or any(
            isinstance(x, dict) and x.get("declaration") for x in files.values()
        ):
            require(("local",), *purposes)
        else:
            raise ValueError("快照来源不明，禁止业务使用")


def snapshot(meta, *purposes, root=None):
    """Every ancestor keeps its own restrictions, including nightly backfills."""
    from . import jobs
    from .data import load

    root = root or jobs.data_root()
    seen = set()
    while True:
        check_manifest(meta, *purposes)
        if "baostock_cn" in (meta.get("dataset") or {}).get("center_sources", []):
            from .formal_cn import verify
            verify(root, meta)
        if (
            meta.get("source", "").startswith("SP500-data")
            or "archive" in (meta.get("feed") or {})
            or any(
                isinstance(x, dict) and "archive" in x
                for x in meta.get("files", {}).values()
            )
        ):
            from .center_governance import require_archive

            sid = next(
                (
                    x["archive"]
                    for x in meta.get("files", {}).values()
                    if isinstance(x, dict) and "archive" in x
                ),
                None,
            )
            require_archive(sid, purposes)
        dataset = meta.get("dataset") or {}
        parent = (meta.get("feed") or {}).get("parent")
        if isinstance(dataset, dict) and dataset.get("parent"):
            if parent:
                raise ValueError("快照父链冲突")
            parent = dataset["parent"]
        if parent is None:
            return
        if (
            not isinstance(parent, str)
            or not re.fullmatch("[0-9a-f]{20}", parent)
            or parent in seen
        ):
            raise ValueError("快照父链无效")
        seen.add(parent)
        try:
            meta = load(root / "snapshots" / parent / "manifest.json")
        except (OSError, ValueError) as exc:
            raise ValueError("快照父链缺失") from exc
        if meta.get("snapshot") != parent:
            raise ValueError("历史父版本身份不符")
        if (
            isinstance(dataset, dict)
            and dataset.get("parent")
            and dataset.get("sha256") != meta.get("sha256")
        ):
            raise ValueError("训练子集与父版本摘要不符")


def historical(plan, config):
    from .backtest_data import AI

    if plan.get("dataset"):
        uses = ["backtest", "validation"]
        if AI.intersection(config.strategies):
            uses.extend(["training", "factor"])
        elif set(config.strategies) - {"spy", "cash", "equal"}:
            uses.append("factor")
        archive(*uses)
        from .center_governance import require_archive

        require_archive(plan["dataset"], uses)
