"""Durable research lineage and single-use, future-only validation windows."""

from .rooms import current as room_context
import json
import pandas as pd
from . import jobs
from .data import digest, sessions, utc
from .policy import (
    FAMILY,
    FORWARD_MIN,
    TRIAL_BUDGET,
    VERSION,
    MIN_PERIODS,
    TARGET,
    GROSS,
    FREEZE,
    ADV,
    CAPITAL,
    FEE,
    COST_BP,
)


def encode(x):
    return json.dumps(x, sort_keys=True, allow_nan=False, ensure_ascii=False)


def submit(db, job_id, params):
    from .validation_protocol import specification
    from .competition import RULES, PROTOCOL
    from .conditional import specification as conditional_specification
    from .opex import annual
    from .learning import recipe,require_enabled
    options=json.loads(params)
    plan=recipe(options.get("window",60),options.get("band_bp",12),options.get("network"),options.get("cn_factors"),options.get("cn_bundle"))
    if jobs.sql(db,"SELECT 1 FROM trial_registry WHERE job_id=?",(job_id,)).fetchone():
        return
    require_enabled(db,plan)

    stamp = utc()
    evidence = annual(db, stamp)
    spec = encode(
        dict(
            version=VERSION,
            independent_validation=specification(),
            competition=PROTOCOL,
            learning=plan,
            followup=conditional_specification(),
            rules=RULES,
            job_parameters_sha256=digest(params.encode()),
            benchmark="equal",
            primary="ensemble",
            target=TARGET,
            market=room_context.get().exchange,
            currency=room_context.get().currency,
            capital_cents=CAPITAL,
            gross_cap=GROSS,
            freeze=FREEZE,
            participation=ADV,
            fee_cents=FEE,
            adverse_bps=COST_BP,
            stress_protocol="execution-1",
            annual_cost_usd=json.loads(params).get("annual_cost_usd"),
            operating_evidence={
                key: evidence[key]
                for key in (
                    "complete",
                    "basis",
                    "start",
                    "end",
                    "sha256",
                    "annual_cost_usd",
                    "verified_months",
                )
            },
            minimum_excess=0,
            family_alpha=0.05,
            holding_sessions=20,
            cost_multipliers=[0, 1, 2, 3],
            minimum_nonoverlap=MIN_PERIODS,
            family_budget=TRIAL_BUDGET,
            holdout="future-only",
        )
    )
    jobs.sql(
        db,
        "INSERT INTO trial_registry VALUES(?,?,?,?) ON CONFLICT(job_id) DO NOTHING",
        (job_id, FAMILY, stamp, spec),
    )


class FrozenTrialMismatch(ValueError):
    """An incompatible registration must not repeatedly crash the queue."""


def begin(db, job, run, params):
    from .validation_protocol import specification
    submit(db, job, params)
    registered = jobs.sql(
        db, "SELECT * FROM trial_registry WHERE job_id=?", (job,)
    ).fetchone()
    spec = json.loads(registered["specification"])
    if spec.get("independent_validation") != specification(executing=True) or spec["version"] != VERSION or spec["job_parameters_sha256"] != digest(
        params.encode()
    ):
        raise FrozenTrialMismatch("试验参数与冻结登记不符")
    seq = jobs.sql(
        db,
        """INSERT INTO trial_counters VALUES(?,1)
       ON CONFLICT(family) DO UPDATE SET attempts=trial_counters.attempts+1 RETURNING attempts""",
        (FAMILY,),
    ).fetchone()["attempts"]
    details = dict(
        job=job,
        family=FAMILY,
        ordinal=seq,
        exploratory=seq > TRIAL_BUDGET,
        spec=spec,
        historical_independent=False,
    )
    jobs.sql(
        db,
        "INSERT INTO trial_attempts VALUES(?,?,?,?)",
        (run, job, utc(), encode(details)),
    )
    return details


def summary(limit=50):
    with jobs.connect() as db:
        counts = {
            r["state"]: r["n"]
            for r in jobs.sql(
                db,
                """SELECT j.state,count(*) AS n
            FROM jobs j JOIN trial_registry t ON t.job_id=j.id WHERE t.family=? GROUP BY j.state""",
                (FAMILY,),
            )
        }
        attempts = jobs.sql(db, "SELECT count(*) AS n FROM trial_attempts").fetchone()[
            "n"
        ]
        old = jobs.sql(
            db,
            "SELECT count(*) AS n FROM jobs j WHERE NOT EXISTS(SELECT 1 FROM trial_registry t WHERE t.job_id=j.id)",
        ).fetchone()["n"]
        rows = jobs.sql(
            db,
            """SELECT t.job_id,j.state,j.run_id,t.submitted_at,t.specification,
            (SELECT count(*) FROM trial_attempts a WHERE a.job_id=t.job_id) AS attempts
            FROM trial_registry t JOIN jobs j ON j.id=t.job_id
            WHERE t.family=? ORDER BY t.submitted_at DESC LIMIT ?""",
            (FAMILY, limit),
        ).fetchall()
    return dict(
        family=FAMILY,
        attempts=attempts,
        legacy_jobs=old,
        budget=TRIAL_BUDGET,
        states=counts,
        historical_independent=False,
        trials=[
            dict(dict(r), specification=json.loads(r["specification"])) for r in rows
        ],
    )


def blinded(db, run):
    return bool(jobs.sql(db, """SELECT 1 FROM forward_plans p
        LEFT JOIN forward_verdicts v ON p.run_id=v.run_id
        WHERE p.run_id=? AND v.run_id IS NULL""", (run,)).fetchone())


def protected(start, end):
    """Never train on an open holdout, including on retries or with another job key."""
    with jobs.connect() as db:
        return bool(
            jobs.sql(
                db,
                """SELECT 1 FROM forward_plans p
            LEFT JOIN forward_verdicts v ON p.run_id=v.run_id
            WHERE p.first_day<=? AND p.last_day>=? AND v.run_id IS NULL LIMIT 1""",
                (end, start),
            ).fetchone()
        )


def require_entry(db, run, report):
    from . import center_rights
    center_rights.snapshot(report["snapshot"],"training","validation","paper")
    if report["snapshot"].get("time_basis")=="historical-assumption" and report["snapshot"].get("files"):
        raise ValueError("回填快照的推定时间不具备正式准入资格")
    if report["snapshot"].get("dataset"):
        raise ValueError("自选历史子集仅供探索，不能用于正式准入")
    trial = report["protocol"].get("trial")
    row = jobs.sql(
        db,
        """SELECT a.protocol FROM trial_attempts a JOIN jobs j ON j.id=a.job_id
        WHERE a.run_id=? AND j.run_id=? AND j.state='done'""",
        (run, run),
    ).fetchone()
    if (
        not trial
        or not row
        or trial != json.loads(row["protocol"])
        or trial["exploratory"]
    ):
        raise ValueError("缺少冻结试验登记或已超过研究族预算")
    if not report["snapshot"].get("point_in_time"):
        raise ValueError("缺少逐日历史成分证据，仅供研究")
    from .competition import RULES, PROTOCOL

    if (
        trial["spec"].get("competition") != PROTOCOL
        or trial["spec"].get("rules") != RULES
    ):
        raise ValueError("未按当前版本冻结模型对照和退化规则")
    audit = report["validation"]
    from .opex import require

    require(db, report["protocol"], audit)
    if (
        not audit["passed"]
        or audit["blockers"]
        or not all(audit["costs"][k]["passed"] for k in ("1", "2", "3"))
    ):
        raise ValueError("对称成本验证未通过")


def reserve(db, run, day, now=None, *, binding=None):
    from .validation_protocol import LONG_TERM
    from .signals import ACCOUNT_TARGET
    required = LONG_TERM if binding else FORWARD_MIN
    # Never annex a day already in progress when the validator approved the candidate.
    stamp = now or utc()
    first = max(
        pd.Timestamp(day),
        pd.Timestamp(stamp)
        .tz_convert(room_context.get().zone)
        .tz_localize(None)
        .normalize(),
    ) + pd.Timedelta(days=1)
    days = (
        sessions(first, first + pd.Timedelta(days=required * 2 + 30))
        .index[:required]
        .strftime("%Y-%m-%d")
        .tolist()
    )
    if len(days) != required:
        raise ValueError("未来观察日历不完整")
    policy = encode(
        dict(
            sessions=required,
            binding=binding,
            nonoverlap=MIN_PERIODS,
            protocol=VERSION,
            cost_multipliers=[1, 2, 3],
            target=ACCOUNT_TARGET if binding else TARGET,
        )
    )
    if jobs.sql(db, "SELECT 1 FROM forward_plans WHERE run_id=?", (run,)).fetchone():
        raise ValueError("该模型已登记终检窗口")
    if jobs.sql(db, "SELECT 1 FROM forward_slots WHERE family=? AND day BETWEEN ? AND ?",
                (FAMILY,days[0],days[-1])).fetchone():
        raise ValueError("同研究族终检区间重叠，禁止重复使用")
    if not jobs.sql(
        db,
        "INSERT INTO forward_plans VALUES(?,?,?,?,?,?) ON CONFLICT(run_id) DO NOTHING",
        (run, FAMILY, stamp, days[0], days[-1], policy),
    ).rowcount:
        raise ValueError("该模型已登记终检窗口")
    for d in days:
        if not jobs.sql(
            db,
            "INSERT INTO forward_slots VALUES(?,?,?) ON CONFLICT(family,day) DO NOTHING",
            (FAMILY, d, run),
        ).rowcount:
            raise ValueError("同研究族终检区间重叠，禁止重复使用")


def reserved_dates(db, run, *, for_record=False):
    """A slot must belong to this run, in the unshifted, originally reserved window."""
    row = jobs.sql(
        db,
        """SELECT p.*,v.run_id AS closed FROM forward_plans p
                LEFT JOIN forward_verdicts v ON p.run_id=v.run_id
                WHERE p.run_id=? AND p.family=?""",
        (run, FAMILY),
    ).fetchone()
    if not row or (for_record and row["closed"]):
        return ()
    stamp = pd.Timestamp(row["registered_at"])
    from .validation_protocol import LONG_TERM
    rules = json.loads(row["policy"])
    required = LONG_TERM if rules.get("binding") else FORWARD_MIN
    if (
        stamp.tzinfo is None
        or str(stamp.tz_convert(room_context.get().zone).date()) >= row["first_day"]
        or rules["sessions"] != required
    ):
        return ()
    slots = tuple(
        r["day"]
        for r in jobs.sql(
            db,
            "SELECT day FROM forward_slots WHERE family=? AND run_id=? ORDER BY day",
            (FAMILY, run),
        ).fetchall()
    )
    expected = tuple(
        sessions(row["first_day"], row["last_day"]).index.strftime("%Y-%m-%d")
    )
    if (
        len(slots) != required
        or slots != expected
        or (slots[0], slots[-1]) != (row["first_day"], row["last_day"])
    ):
        return ()
    return slots


def eligible_slot(run, day, previous):
    with jobs.connect() as db:
        slots = reserved_dates(db, run, for_record=True)
    return 0 <= previous < len(slots) and slots[previous] == day


def plan(run):
    with jobs.connect() as db:
        r = jobs.sql(
            db, "SELECT * FROM forward_plans WHERE run_id=?", (run,)
        ).fetchone()
        return dict(r) if r else None


def finish(db, run, verdict):
    content = encode(verdict)
    old = jobs.sql(db, "SELECT evidence FROM forward_verdicts WHERE run_id=?", (run,)).fetchone()
    if old:
        if old["evidence"] != content:
            raise ValueError("已封存的独立验证结果不允许更换")
        return False
    inserted = jobs.sql(
        db,
        "INSERT INTO forward_verdicts VALUES(?,?,?) ON CONFLICT(run_id) DO NOTHING",
        (run, utc(), content),
    ).rowcount
    existing = jobs.sql(
        db, "SELECT evidence FROM forward_verdicts WHERE run_id=?", (run,)
    ).fetchone()
    if existing["evidence"] != content:
        raise ValueError("已封存的独立验证结果不允许更换")
    return bool(inserted)
