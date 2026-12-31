"""Independent review queue. Historical matching stays in backtest_jobs."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import time
import traceback
from typing import Literal
from uuid import uuid4
from pydantic import Field, model_validator

from . import backtest_jobs as history, jobs, opex, resources, profit_policy as rules
from .backtest_data import Config, NAMES, RANGES
from .data import digest, load, utc
from .jobs import sql
from .profit_probes import EVENTS, SIZES, probe
from .profit_review import review
from .strategy_rules import Strict, encode

STRESSES = ["zero", "high", "double", "extreme", "thin", "delay", "spread"]


class Request(Strict):
    method: Literal[
        "complete",
        "strategy",
        "factor",
        "model",
        "portfolio",
        "rolling",
        "stress",
        "competition",
    ] = "complete"
    benchmark: Literal["equal", "cash", "spy"] = "equal"
    strategies: list[str] = Field(
        default_factory=lambda: list(NAMES), min_length=1, max_length=10
    )
    period: str = "50y"
    start: str | None = None
    end: str | None = None
    capital: int = Field(100000, ge=1000, le=100000000)
    pool: Literal[0, 30, 100, 300] = 100
    paths: int = Field(1000, ge=100, le=100000)
    window: Literal["fixed", "expanding"] = "fixed"
    train: int = Field(504, ge=126, le=2520)
    test: int = Field(252, ge=21, le=504)
    step: int = Field(21, ge=5, le=63)
    drawdown: float = Field(rules.LIMIT, ge=0.01, le=rules.LIMIT)
    seconds: int = Field(1800, ge=30, le=7200)
    max_experiments: int = Field(360, ge=1, le=1000)
    capitals: list[int] = Field(
        default_factory=lambda: list(SIZES), min_length=1, max_length=10
    )

    @model_validator(mode="after")
    def validate_plan(self):
        if len(set(self.strategies)) != len(self.strategies) or set(
            self.strategies
        ) - set(NAMES):
            raise ValueError("策略重复或尚未登记")
        if len(set(self.capitals)) != len(self.capitals) or any(
            not 1000 <= v <= 100000000 for v in self.capitals
        ):
            raise ValueError("资金档位无效")
        return self

    def configuration(self):
        names = list(self.strategies)
        for key in [
            self.benchmark,
            *(
                {
                    "factor": ["multi", "ai"],
                    "model": ["ai"],
                    "portfolio": ["blend"],
                    "competition": ["ai", "adaptive"],
                }.get(self.method, [])
            ),
        ]:
            if key not in names:
                names.append(key)
        # Upper bound includes every planned capital, horizon, perturbation and base run.
        n = len(names) * (
            len(STRESSES)
            + 1
            + len(set(self.capitals) - {self.capital})
            + len(RANGES)
            + 4
            + len(EVENTS)
        )
        # Cash has no orders, so start-date replays would only duplicate its flat curve.
        if "cash" in names:
            n -= len(RANGES)
        if n > min(
            self.max_experiments, int(os.getenv("AFQ_PROFIT_MAX_EXPERIMENTS", "360"))
        ):
            raise ValueError("验证计划超过最大实验数")
        return Config(
            **self.model_dump(
                include={
                    "period",
                    "start",
                    "end",
                    "capital",
                    "pool",
                    "drawdown",
                    "window",
                    "train",
                    "test",
                    "step",
                }
            ),
            strategies=names,
            stress=STRESSES,
            paths=min(self.paths, 1000),
        ), n


def version():
    root = Path(__file__).parent
    return digest(
        b"".join(
            f.read_bytes().replace(b"\r\n", b"\n")
            for f in sorted(
                [
                    *(
                        root / ("profit_" + name + ".py")
                        for name in ("metrics", "policy", "probes", "review", "jobs")
                    ),
                    root / "robustness.py",
                    root / "competition.py",
                    root / "opex.py",
                ]
            )
        )
    )


def register(plan, source="manual", repeat=False):
    c, budget = plan.configuration()
    bid = history.submit(c)
    with jobs.connect() as db:
        cfg = dict(
            settings=plan.model_dump(),
            code=version(),
            backtest_id=bid,
            policy=rules.RULES,
        )
        key = digest(encode(cfg).encode())
        if not repeat:
            found = sql(
                db,
                "SELECT id FROM profit_queue WHERE fingerprint=? AND state='done' ORDER BY created DESC LIMIT 1",
                (key,),
            ).fetchone()
            if found:
                return found["id"]
        uid = uuid4().hex
        now = utc()
        if not sql(
            db,
            """INSERT INTO profit_queue
            (id,backtest_id,fingerprint,rule_version,config,created,changed,state,note,attempts,source)
            VALUES (?,?,?,?,?,?,?,'waiting','等待封存回测',?,?) ON CONFLICT DO NOTHING""",
            (uid, bid, key, rules.VERSION, encode(cfg), now, now, budget, source),
        ).rowcount:
            return sql(
                db,
                "SELECT id FROM profit_queue WHERE fingerprint=? AND state IN ('waiting','running')",
                (key,),
            ).fetchone()["id"]
        jobs.audit(db, uid, "profit-queued", key)
        sql(db,"""INSERT INTO center_dependencies
            SELECT part_id,'profit',?,first_day,last_day,symbols,? FROM center_dependencies
            WHERE consumer='backtest' AND target=? ON CONFLICT DO NOTHING""",(uid,now,bid))
        return uid


def read(db, uid):
    rec = sql(
        db, "SELECT seal FROM profit_evidence WHERE validation_id=?", (uid,)
    ).fetchone()
    if not rec:
        raise ValueError("验证尚未封存")
    data = history.get(rec["seal"])
    if data["validation_id"] != uid:
        raise ValueError("验证标识不匹配")
    return data


def claim():
    now = time.time()
    with jobs.connect() as db:
        from .runtime_control import allowed
        if not allowed(db, "profit", lock=True):
            return
        row = sql(
            db,
            """SELECT q.*,h.state AS upstream,e.seal FROM profit_queue q
            JOIN historical_runs h ON q.backtest_id=h.id LEFT JOIN historical_evidence e ON e.run_id=h.id
            WHERE (q.state='waiting' OR (q.state='running' AND q.lease<?))
            AND h.state IN ('done','cancelled','failed') ORDER BY q.created LIMIT 1""",
            (now,),
        ).fetchone()
        if not row:
            return
        owner = uuid4().hex
        if sql(
            db,
            """UPDATE profit_queue SET owner=?,state='running',changed=?,lease=?
                WHERE id=? AND (state='waiting' OR (state='running' AND lease<?))""",
            (owner, utc(), now + 240, row["id"], now),
        ).rowcount:
            jobs.audit(db, row["id"], "profit-claim", owner)
            return dict(row), owner


def count_trials(db, stamp):
    # Include failed and canceled research. Frozen family budget is a conservative floor.
    counts = {}
    for table in ("strategy_runs", "factor_studies", "profit_queue"):
        counts[table] = int(
            sql(
                db,
                f"SELECT coalesce(sum(attempts),0) AS n FROM {table} WHERE created<=?",
                (stamp,),
            ).fetchone()["n"]
        )
    counts["training"] = sql(
        db, "SELECT count(*) AS n FROM trial_attempts WHERE started_at<=?", (stamp,)
    ).fetchone()["n"]
    counts["other_history"] = sum(
        json.loads(r["plan"])["experiments"]
        for r in sql(
            db,
            """SELECT plan FROM historical_runs h WHERE created<=? AND NOT EXISTS
           (SELECT 1 FROM profit_queue q WHERE q.backtest_id=h.id AND q.created<=?)""",
            (stamp, stamp),
        )
    )
    return counts


def process():
    claimed = claim()
    if not claimed:
        return False
    rec, owner = claimed
    uid = rec["id"]
    points = json.loads(rec["checkpoints"])
    start = time.monotonic()
    cfg = json.loads(rec["config"])
    plan = cfg["settings"]
    deadline = start + min(plan["seconds"], int(os.getenv("AFQ_MAX_SECONDS", "3600")))
    poll = 0
    peak = 0

    def update(state, note, result=None):
        with jobs.connect() as db:
            now = utc()
            if not sql(
                db,
                """UPDATE profit_queue SET state=?,note=?,changed=?,lease=?,checkpoints=?
                WHERE id=? AND owner=? AND state='running' AND lease>?""",
                (
                    state,
                    note,
                    now,
                    time.time() + 240,
                    encode(points),
                    uid,
                    owner,
                    time.time(),
                ),
            ).rowcount:
                raise InterruptedError
            if state != "running":
                jobs.audit(db, uid, "profit-" + state, note)
            if result:
                data, seal = result
                summaries = {}
                for k, row in data["results"].items():
                    summaries[k] = {
                        a: row[a]
                        for a in (
                            "admission_status",
                            "validation_status",
                            "risk_level",
                            "evidence_confidence",
                            "profitability_score",
                        )
                    }
                    for action in row["feedback"]:
                        sql(
                            db,
                            "INSERT INTO profit_feedback VALUES(?,?,?,?,?,?)",
                            (
                                uuid4().hex,
                                uid,
                                k,
                                action["center"],
                                action["task"],
                                now,
                            ),
                        )
                sql(
                    db,
                    "INSERT INTO profit_evidence VALUES(?,?,?,?,?)",
                    (uid, seal, now, data["next_validation_at"], encode(summaries)),
                )

    def check(note="核验历史证据", force=False):
        nonlocal poll, peak
        now = time.monotonic()
        if now > deadline:
            raise TimeoutError("验证计算超时")
        if now < poll and not force:
            return
        poll = now + 5
        peak = max(peak, resources.resident_mb() or 0)
        if (
            peak > int(os.getenv("AFQ_MAX_MEMORY_MB", "3072"))
            or resources.budget_free_bytes(jobs.data_root())
            < int(os.getenv("AFQ_MIN_FREE_MB", "512")) * 1048576
        ):
            raise ValueError("验证资源预算不足")
        resources.worker_state(jobs.data_root())
        update("running", note)

    def checkpoint(key, fn):
        if key in points:
            saved = history.get(points[key])
            if saved["id"] != uid or saved["key"] != key:
                raise ValueError("验证检查点不匹配")
            return saved["data"]
        check(key)
        data = fn()
        points[key] = history.put(dict(id=uid, key=key, data=data))
        check(key + " 已核验", True)
        return data

    try:
        if not rec["seal"]:
            raise ValueError("回测未完成，禁止引用不完整结果")
        if (
            rec["rule_version"] != rules.VERSION
            or cfg["code"] != version()
            or digest(encode(cfg).encode()) != rec["fingerprint"]
        ):
            raise ValueError("验证版本变化，请重新验证")
        report = history.get(rec["seal"])
        c, _ = Request(**plan).configuration()
        if (
            report["config"] != c.model_dump()
            or report["backtest_id"] != rec["backtest_id"]
        ):
            raise ValueError("回测版本与申请不符")
        history.check_holdout(report["plan"])

        def scope():
            with jobs.connect() as db:
                return dict(
                    opex=opex.coverage(db, *report["actual"]),
                    trials=count_trials(db, rec["created"]),
                )

        frozen = checkpoint("scope", scope)
        attempts = max(32, sum(frozen["trials"].values()))
        probes = checkpoint(
            "analysis",
            lambda: probe(report, attempts, plan["capitals"], check, checkpoint),
        )
        results = {
            k: checkpoint(
                "review/" + k,
                lambda: review(
                    k, report, probes, frozen["opex"], attempts, plan, check
                ),
            )
            for k in report["strategies"]
        }
        h = report["plan"]
        history.check_holdout(h)
        if h["code"] != history.code_id() or cfg["code"] != version():
            raise ValueError("运行期间代码版本变化")
        now = utc()
        folds = [{k: v for k, v in f.items() if k != "model"} for f in report["folds"]]
        actual = sum(
            1
            + len(r["stress"])
            + len(r["capital"])
            - 1
            + len(r["nearby"])
            + len(r["horizons"])
            + len(r["crisis_probes"])
            for r in results.values()
        )
        data = dict(
            validation_id=uid,
            validation_rule_version=rules.VERSION,
            validation_type=plan["method"],
            config=cfg,
            created_at=rec["created"],
            completed_at=now,
            next_validation_at=(
                datetime.fromisoformat(now) + timedelta(days=30)
            ).isoformat(),
            backtest_ids=[rec["backtest_id"]],
            backtest_seal=rec["seal"],
            dataset_version=h["dataset"],
            universe_version=probes["coverage"]["versions"][
                "membership_intervals.parquet"
            ],
            model_version=report["predictions"],
            factor_versions=h["factors"],
            plan=h,
            actual=report["actual"],
            sessions=len(report["days"]),
            stocks=report["stocks"],
            coverage=probes["coverage"],
            folds=folds,
            experiments=actual,
            trial_budget=attempts,
            **frozen,
            model=probes["model"],
            models=probes["recipes"],
            factors=probes["factors"],
            results=results,
            holdout_period=None,
            independent=False,
            live_trading=False,
            resources=dict(peak_mb=peak, seconds=time.monotonic() - start),
        )
        seal = history.put(data)
        update("done", "已追加独立审查记录", (data, seal))
    except InterruptedError:
        pass
    except Exception as exc:
        traceback.print_exc()
        try:
            update("failed", str(exc)[:200])
        except InterruptedError:
            pass
    return True


def schedule():
    """Recheck the latest plan when data or calculation code changes, or on expiry."""
    with jobs.connect() as db:
        if sql(
            db, "SELECT 1 FROM profit_queue WHERE state IN ('waiting','running')"
        ).fetchone():
            return
        r = sql(
            db,
            """SELECT q.config,q.state,e.next_validation,h.plan FROM profit_queue q
              JOIN historical_runs h ON h.id=q.backtest_id LEFT JOIN profit_evidence e ON q.id=e.validation_id
              ORDER BY q.created DESC LIMIT 1""",
        ).fetchone()
        if not r or r["state"] != "done":
            return
        prior = json.loads(r["plan"])
        changed = (
            load(jobs.data_root() / "history/latest.json")["snapshot"] != prior["dataset"]
            or prior.get("code") != history.code_id()
            or json.loads(r["config"]).get("code") != version()
        )
        if not changed and r["next_validation"] > utc():
            return
    register(
        Request(**json.loads(r["config"])["settings"]),
        "revision" if changed else "monthly",
        True,
    )


def idle():
    from .runtime_control import active
    if not active("profit"):
        return False
    try:
        if process():
            return True
        if time.monotonic() >= getattr(idle, "poll", 0):
            idle.poll = time.monotonic() + max(
                30, int(os.getenv("AFQ_PROFIT_POLL", "90"))
            )
            from .profit_intake import consume

            consume()
            from .validation_center import weekly
            weekly()
            schedule()
    except Exception:
        traceback.print_exc()
    return False
