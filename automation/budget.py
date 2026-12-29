"""Reservations share the orchestrator row lock. No paid transport is registered."""

import json
from datetime import datetime, timezone
from decimal import Decimal
from afq.jobs import sql
from afq.data import utc
from .contracts import ACCOUNTS, B, CFG, ROOT


# Operational subscription slots are versioned with the deployment. Changing
# them must not invalidate a pending review's frozen acceptance criteria.
def _subscription_limits():
    limits = json.loads((ROOT / "subscription_limits.json").read_text(encoding="utf8"))
    if not isinstance(limits, dict) or set(limits) != {"agent_b"}:
        raise ValueError("Expected Agent B subscription settings")
    entry = limits["agent_b"]
    if not isinstance(entry, dict) or set(entry) != {"max_runs"}:
        raise ValueError("Only max_runs is supported")
    count = entry["max_runs"]
    # Only an explicit JSON null means unlimited. Zero disables reservations.
    if count is not None and (type(count) is not int or count < 0):
        raise ValueError("Invalid daily subscription limit")
    return {B: count}


SUBSCRIPTION_LIMITS = _subscription_limits()


def daily_limit(name, mode="subscription"):
    if mode == "subscription" and name in SUBSCRIPTION_LIMITS:
        return SUBSCRIPTION_LIMITS[name]
    return CFG[name.lower()]["max_runs"]


def accounts(db):
    day = datetime.now(timezone.utc).date().isoformat()
    result = []
    for name in ACCOUNTS:
        rows = sql(
            db,
            """SELECT * FROM automation_usage WHERE account=?
                   AND (day>=? OR status IN ('RESERVED','UNRECONCILED'))""",
            (name, day[:7]),
        ).fetchall()
        daily = [r for r in rows if r["day"] == day]
        monthly = [r for r in rows if r["day"].startswith(day[:7])]

        def tokens(items):
            return (
                sum(r["input_tokens"] + r["output_tokens"] for r in items)
                if all(
                    r["input_tokens"] is not None and r["output_tokens"] is not None
                    for r in items
                )
                else None
            )

        reserved = sum(
            r["reserved_micros"]
            for r in rows
            if r["status"] in ("RESERVED", "UNRECONCILED")
        )
        confirmed = (
            sum(r["confirmed_micros"] for r in daily)
            if daily and all(r["confirmed_micros"] is not None for r in daily)
            else None
        )
        result.append(
            dict(
                account=name,
                daily_runs=len(daily),
                max_runs=daily_limit(name),
                daily_tokens=tokens(daily),
                monthly_tokens=tokens(monthly),
                reserved_usd=reserved / 1e6,
                confirmed_usd=None if confirmed is None else confirmed / 1e6,
                remaining_usd=remaining(db, CFG["budget"]) / 1e6,
            )
        )
    return result


def remaining(db, policy):
    day = utc()[:10]
    available = []
    for period, setting in [(day, "daily_limit_usd"), (day[:7], "monthly_limit_usd")]:
        spent = (
            sql(
                db,
                """SELECT SUM(CASE WHEN status IN ('RESERVED','UNRECONCILED') THEN reserved_micros
                           WHEN day LIKE ? THEN confirmed_micros ELSE 0 END) AS total FROM automation_usage""",
                (period + "%",),
            ).fetchone()["total"]
            or 0
        )
        limit = Decimal(str(policy[setting])) * (1 - Decimal(str(policy["margin"])))
        available.append(int(limit * 1000000) - spent)
    return max(0, min(available))


def reserve(db, run, name, *, mode="subscription", micros=None, policy=None):
    policy = policy or CFG["budget"]
    sql(db, "UPDATE automation_state SET id=id WHERE id=1")
    if name not in ACCOUNTS or mode not in ("paid", "subscription"):
        return False
    if mode == "paid":
        if (
            not policy["paid_api_enabled"]
            or type(micros) is not int
            or not 0 < micros <= remaining(db, policy)
        ):
            return False
    elif policy["strict_request_limit"] or name == "INVESTMENT_AI":
        return False
    else:
        micros = 0  # Subscription slots are bounded by count, monetary cost stays NULL.
    stamp = utc()
    limit = daily_limit(name, mode)
    if limit is not None:
        count = sql(
            db,
            "SELECT count(*) AS n FROM automation_usage WHERE day=? AND account=?",
            (stamp[:10], name),
        ).fetchone()["n"]
        if count >= limit:
            return False
    return bool(
        sql(
            db,
            """INSERT INTO automation_usage(id,account,day,status,mode,reserved_micros,created_at)
                   VALUES(?,?,?,'RESERVED',?,?,?) ON CONFLICT(id) DO NOTHING""",
            (run, name, stamp[:10], mode, micros, stamp),
        ).rowcount
    )


def settle(db, run, usage=None, confirmed=None):
    usage = usage or {}
    if confirmed is not None and (type(confirmed) is not int or confirmed < 0):
        raise ValueError("invalid cost")
    values = [
        usage.get(k) for k in ("input_tokens", "cached_input_tokens", "output_tokens")
    ]
    if any(
        v is not None and (type(v) is not int or v < 0 or v >= 2**62) for v in values
    ):
        raise ValueError("invalid usage")
    sql(
        db,
        """UPDATE automation_usage SET status=?,confirmed_micros=?,input_tokens=COALESCE(?,input_tokens),
        cached_tokens=COALESCE(?,cached_tokens),output_tokens=COALESCE(?,output_tokens)
        WHERE id=? AND status IN ('RESERVED','UNRECONCILED')""",
        (
            "SETTLED" if confirmed is not None else "UNRECONCILED",
            confirmed,
            *values,
            run,
        ),
    )
