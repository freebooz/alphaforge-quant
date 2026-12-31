"""Fail-closed evidence contract shared by CLI, worker, and HTTP readers."""

import json
import re

from .data import digest, load, reopen, symbol_axis
from .policy import STRATEGIES, COMPARISONS, TAGS, VERSION, PREVIOUS

REQUIRED = {
    "features.parquet",
    "predictions.parquet",
    "outcomes.parquet",
    "protocol.json",
    "report.json",
    "report.md",
    "models.json",
    "paper-incremental.json",
    *(
        f"models/{tag}/{name}"
        for tag in TAGS
        for name in ("model.json", "ranker.txt", "weights.pt")
    ),
    *(f"{phase}-{s}.json" for phase in ("paper", "backtest") for s in STRATEGIES),
}
LEGACY = "AFM-1.0-price-v1"


def verify(root, run, expected_seal=None):
    if not re.fullmatch("[a-f0-9]{32}", run):
        raise ValueError("运行编号无效")
    try:
        return _verify(root, run, expected_seal)
    except (
        OSError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OverflowError,
    ) as exc:
        raise ValueError("研究证据缺失或内容不完整") from exc


def _verify(root, run, expected_seal):
    out = root / "runs" / run
    raw = (out / "checksums.json").read_bytes()
    if expected_seal and digest(raw) != expected_seal:
        raise ValueError("已封存清单发生变更")
    hashes = json.loads(raw)
    protocol = load(out / "protocol.json")
    modern = protocol.get("competition") == "AFQ-12"
    trial = protocol.get("trial")
    if trial and trial["spec"].get("competition") != protocol.get("competition"):
        raise ValueError("试验登记和模型对照版本不一致")
    strategies_expected = COMPARISONS if modern else STRATEGIES
    required = REQUIRED | {
        f"{phase}-{s}.json"
        for phase in ("paper", "backtest")
        for s in strategies_expected
    }
    if modern:
        from . import conditional
        if "learning" in protocol:
            from .learning import recipe
            plan=protocol["learning"]
            if (plan!=recipe(protocol["window"],plan["band_bp"],plan.get("network"),plan.get("cn_factors"),plan.get("cn_bundle")) or
                (trial and trial["spec"].get("learning")!=plan)):
                raise ValueError("训练配方与登记不符")
            required |= {"path-outcomes.parquet"}
            if plan.get("network"):
                required |= {f"models/{tag}/sequence.pt" for tag in TAGS}

        decision = load(out / "report.json")
        extra = conditional.registered(protocol, decision["gate"])
        if extra != ("followup" in decision["competition"]):
            raise ValueError("失败后的研究与预登记不一致")
        if extra:
            required |= {"conditional.parquet", "conditional-ledger.json"}
    if not isinstance(hashes, dict) or set(hashes) != required:
        raise ValueError("产物集合与研究协议不匹配")
    for name, expected in hashes.items():
        path = out / name
        if (
            not path.resolve().is_relative_to(out.resolve())
            or not path.stat().st_size
            or digest(path.read_bytes()) != expected
        ):
            raise ValueError(f"归档校验失败 {name}")
    report = load(out / "report.json")
    if protocol != load(out / "protocol.json") or (
        "competition" in protocol and not modern
    ):
        raise ValueError("未知或变更的研究协议")
    if modern:
        from .competition import RULES

        contest = report["competition"]
        if (
            protocol["rules"] != RULES
            or contest["auto_promoted"] is not False
            or (
                report["gate"]["status"] == "candidate"
                and (contest["blockers"] or contest["models"]["ensemble"]["degenerate"])
            )
        ):
            raise ValueError("模型竞赛证据与准入不符")
    legacy = protocol["version"] == LEGACY
    if (
        not legacy
        and protocol["version"] not in (VERSION, PREVIOUS)
        or protocol != report["protocol"]
        or run != report["run_id"]
        or run != protocol["run_id"]
        or report["live_enabled"] is not False
        or report["reconciled"] is not True
        or report["forward_days"] != 0
        or report["gate"]["status"] not in ("candidate", "rejected", "quarantined")
    ):
        raise ValueError("运行编号、证据版本或研究状态不一致")
    bars, meta = reopen(root, protocol["snapshot"])
    axis = symbol_axis(bars.symbol.unique())
    if (
        meta != report["snapshot"]
        or len(bars) != meta["rows"]
        or sorted(axis) != meta["symbols"]
        or (not legacy and axis != protocol["axis"])
    ):
        raise ValueError("行情快照与研究协议不一致")
    if protocol["version"] == VERSION:
        if (
            set(report["validation"]["costs"]) != {"0", "1", "2", "3"}
            or not report["coverage"]["mature_oos"]
        ):
            raise ValueError("缺少时点样本或成本对照")
        if (
            report["gate"]["status"] == "candidate"
            and not report["validation"]["passed"]
        ):
            raise ValueError("盈利验证与候选状态不一致")
    notes = load(out / "models.json")
    if notes != report["models"] or [m["model"] for m in notes] != list(TAGS):
        raise ValueError("模型清单错误")
    for item in notes:
        tag = item["model"]
        model = load(out / "models" / tag / "model.json")
        if (
            tag != model["tag"]
            or model["names"] != protocol["names"]
            or item["boundaries"] != model["boundaries"]
            or (not legacy and model["axis"] != axis)
            or any(
                model["hashes"][f] != hashes[f"models/{tag}/{f}"]
                for f in ("weights.pt", "ranker.txt")
            )
        ):
            raise ValueError("模型与协议不一致")
    for phase, days in (("backtest", 756), ("paper", 126)):
        section = report[phase]
        strategies = set(strategies_expected)
        if phase == "paper":
            strategies.add("incremental")
        if len(section["dates"]) != days or set(section["strategies"]) != strategies:
            raise ValueError("缺少策略或评估交易日")
        for name, record in section["strategies"].items():
            book = load(out / f"{phase}-{name}.json")
            ledger = book["ledger"]
            label = "ensemble" if legacy and name == "incremental" else name
            if (
                book["strategy"] != label
                or book["reconciled"] is not True
                or len(book["nav"]) != days
                or [v / 100 for v in book["nav"]] != record["nav"]
                or book["metrics"] != record["metrics"]
                or book["frozen"] != record["frozen"]
                or ledger["cash"] / 100 != book["cash_usd"]
                or dict(zip(axis, ledger["qty"], strict=True)) != book["positions"]
            ):
                raise ValueError("账本与报告不一致")
    return report
