"""Server-side validation inputs. Only a sealed, matching run can consume a verdict."""

from __future__ import annotations

from .rooms import current as room_context
from dataclasses import asdict
from functools import lru_cache
from importlib.metadata import version
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
import sys

from . import jobs, policy, profit_policy
from .data import digest, utc
from .execution import CORE
from .strategy_risk import LIMITS
from .strategy_rules import encode

LONG_TERM = 252
STAGES = (30, 90, LONG_TERM)
WINDOWS = (20, 30, 60, 120, 250, LONG_TERM)
REVIEW_DAYS = 20
EXPIRY_DAYS = 60


def minimum_excess():
    """Operator-defined lower bound above costs, in basis points for the full holdout."""
    raw = os.getenv("AFQ_VALIDATION_MIN_EXCESS_BP", "").strip()
    if not raw:
        return None
    if not raw.isascii() or not raw.isdigit() or not 1 <= int(raw) <= 10000:
        raise ValueError("独立验证最低改善幅度须设为 1 至 10000 个基点")
    return int(raw) / 10000


@lru_cache(maxsize=1)
def environment():
    return dict(
        python=sys.version,
        platform=sys.platform,
        packages={
            p: version(p)
            for p in (
                "numpy",
                "pandas",
                "scipy",
                "exchange-calendars",
                "torch",
                "lightgbm",
                "pyarrow",
                "duckdb",
                "polars",
            )
        },
        native=digest(Path(CORE._name).read_bytes()) if CORE else None,
    )


def training_environment(*, executing=False):
    """Pin the target worker build on CPU control services, never at execution."""
    local = environment()
    expected = os.getenv("AFQ_EXPECTED_WORKER_TORCH")
    if executing or not expected:
        return local
    installed = local["packages"]["torch"]
    if expected == installed:
        return local
    if not installed.endswith("+cpu") or expected != installed.removesuffix("+cpu") + "+cu130":
        raise ValueError("训练镜像与登记服务的 PyTorch 版本不兼容")
    return {**local, "packages": {**local["packages"], "torch": expected}}


def specification(*, executing=False):
    from .profit_watch import LIMITED_WEIGHT

    root = Path(__file__).parent
    files = (
        "policy",
        "profit_policy",
        "profit_watch",
        "strategy_risk",
        "supervision",
        "forward",
        "signals",
        "execution",
        "research",
        "validation",
        "monitor",
        "competition",
        "learning",
        "models",
        "data",
        "validation_protocol",
        "validation_shadow",
        "trials",
        "opex",
        "registry",
        "sim_store",
        "sim_engine",
        "sim_ledger",
        "sim_runtime",
        "sim_decision",
        "factor_engine",
        "model_temporal",
        "feeds",
        "path_feedback",
        "strategy_rotation",
        "strategy_rules",
        "trading_control",
        "runtime_control",
        "runtime_daily",
        "sim_actions",
        "sim_insights",
    )
    return dict(
        protocol=profit_policy.VERSION,
        code=digest(
            b"".join(
                (root / (s + ".py")).read_bytes().replace(b"\r\n", b"\n") for s in files
            )
        ),
        runtime=training_environment(executing=executing),
        stages=list(STAGES),
        limited_weight=LIMITED_WEIGHT,
        benchmark="equal",
        minimum_excess=minimum_excess(),
        min_effective_periods=policy.MIN_PERIODS,
        stress_drawdown=profit_policy.LIMIT,
        review_days=REVIEW_DAYS,
        expiry_days=EXPIRY_DAYS,
        risk=asdict(LIMITS),
        rules=profit_policy.RULES,
        capital=policy.CAPITAL,
        fee=policy.FEE,
        adverse_bp=policy.COST_BP,
        participation=policy.ADV,
        market=room_context.get().exchange,
        strategy="ensemble",
        family_alpha=0.05,
        family_budget=policy.TRIAL_BUDGET,
        live_trading=False,
    )


def binding(db, run, version, report):
    spec = report["protocol"]["trial"]["spec"].get("independent_validation")
    if not spec or spec != specification():
        raise ValueError("独立验证规则、运行环境或执行程序与预登记不符")
    seal = jobs.sql(
        db, "SELECT sha256 FROM run_seals WHERE run_id=?", (run,)
    ).fetchone()
    axis = report["protocol"].get("axis")
    if (
        not seal
        or not seal["sha256"]
        or not report["snapshot"].get("snapshot")
        or not axis
        or len(axis) != len(set(axis))
        or axis[-1] != room_context.get().benchmark
    ):
        raise ValueError("缺少冻结报告、行情快照或证券池，不能登记终检窗口")
    return dict(
        run=run,
        version=version,
        seal=seal["sha256"],
        specification=digest(encode(spec).encode()),
        snapshot=report["snapshot"].get("snapshot"),
        axis=axis,
    )


def reviewed_at(row, version, account_id=None):
    """Use the same verified renewal for the deadline and its read-only display."""
    renewed = json.loads(row["receipt"] or "{}")
    valid_renewal = (
        renewed.get("source") == "REALTIME_PAPER"
        and renewed.get("version") == version
        and renewed.get("recent_fills", 0) > 0
        and renewed.get("days", 0) >= 30
        and renewed.get("receipt", {}).get("chain")
        and (account_id is None or renewed["account"] == account_id)
    )
    return datetime.fromisoformat(
        row["renewal"] if valid_renewal else row["reviewed_at"]
    )


def admission_error(db, run, version, *, account=None, account_id=None):
    """Check the immutable approval again at use time, including after a rotation."""
    row = jobs.sql(
        db,
        """SELECT s.sha256,p.policy,v.evidence,v.reviewed_at,
        (SELECT seal FROM validation_shadow WHERE run_id=s.run_id AND day=p.last_day) AS head,
        (SELECT count(*) FROM validation_shadow WHERE run_id=s.run_id) AS days,
        (SELECT body FROM validation_reviews WHERE run_id=s.run_id
         AND phase='REALTIME_PAPER' AND state='NORMAL' ORDER BY day DESC LIMIT 1) AS receipt,
        (SELECT created FROM validation_reviews WHERE run_id=s.run_id
         AND phase='REALTIME_PAPER' AND state='NORMAL' ORDER BY day DESC LIMIT 1) AS renewal
        FROM run_seals s JOIN forward_plans p ON p.run_id=s.run_id
        JOIN forward_verdicts v ON v.run_id=s.run_id WHERE s.run_id=?""",
        (run,),
    ).fetchone()
    if not row:
        return "缺少同版本独立终检与模型封存记录"
    try:
        plan, verdict = json.loads(row["policy"]), json.loads(row["evidence"])
        bound = plan["binding"]
        verified = verdict["forward_execution"]
        minimum = minimum_excess()
        if minimum is None or verified.get("minimum_excess") != minimum:
            return "最低投资改善幅度未预登记或与终检不符"
        account_id = account["id"] if account else account_id
        reviewed = reviewed_at(row, version, account_id)
        if (
            not timedelta(0)
            <= datetime.fromisoformat(utc()) - reviewed
            < timedelta(days=EXPIRY_DAYS)
        ):
            return "独立验收已过期，须核查连续模拟记录"
        if not (
            plan["sessions"]
            == LONG_TERM
            == verdict["qualified"]
            == verified["sessions"]
            and verdict["passed"] is True
            and verified["passed"] is True
            and bound == verified["binding"]
            and bound["run"] == run
            and bound["version"] + 1 == version
            and bound["seal"] == row["sha256"]
            and bound["specification"] == digest(encode(specification()).encode())
            and bound["snapshot"]
            and bound["axis"]
            and row["days"] == LONG_TERM
            and row["head"] == verified["head"]
        ):
            return "终检、运行版本、程序或验收规则不匹配"
        if account is not None and (
            max(account["initial"], account["capital"]) > policy.CAPITAL
            or account["watch"] != bound["axis"]
            or account["fee"] != policy.FEE
            or account["slip"] != policy.COST_BP
            or account["lag"] != 1
            or account["strategy"] != "ensemble"
        ):
            return "资金、证券池、策略或交易成本超出独立验证范围"
    except (ValueError, KeyError, TypeError, OSError):
        return "独立验证证据不完整"
    return ""


def shadow_error(db, run, version):
    row = jobs.sql(
        db,
        """SELECT p.policy,s.sha256 FROM forward_plans p
        JOIN run_seals s ON s.run_id=p.run_id LEFT JOIN forward_verdicts v ON v.run_id=p.run_id
        WHERE p.run_id=? AND v.run_id IS NULL""",
        (run,),
    ).fetchone()
    if row:
        try:
            frozen = json.loads(row["policy"])["binding"]
            if (
                frozen["run"] == run
                and frozen["version"] == version
                and frozen["seal"] == row["sha256"]
                and frozen["specification"] == digest(encode(specification()).encode())
            ):
                return ""
        except (TypeError, KeyError, ValueError, OSError):
            pass
    return "缺少同版本、未封存的影子验证计划"
