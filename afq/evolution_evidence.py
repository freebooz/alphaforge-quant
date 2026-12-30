"""Evidence for automatic investment evolution. Never import engineering releases as investments."""
import json

from .jobs import sql
from .data import digest


def prospective_switches(db):
    from .strategy_continuous import verified, restore
    from .strategy_evolution import MIN_GAIN
    result = {}
    mandates = sql(db, """SELECT m.* FROM strategy_mandates m JOIN strategy_evidence e
                ON m.study=e.id AND m.seed=e.seal WHERE m.mode='observe'""").fetchall()
    for mandate in mandates:
        uid = mandate["id"]
        book = sql(db, "SELECT * FROM strategy_books WHERE id=?", (uid,)).fetchone()
        if not book or not book["seq"]:
            continue
        state = restore(db, mandate, book)
        previous = mandate["seed"]
        approved = set()
        seen = 0
        for row in sql(db, "SELECT * FROM strategy_sessions WHERE portfolio=? ORDER BY seq", (uid,)):
            item = verified(row)
            seen += 1
            if (item["prospective"] is not True or row["previous"] != previous or row["seq"] != seen):
                raise ValueError("组合前瞻序列中断")
            previous = row["seal"]
            for action in item["actions"]:
                event, version = action.get("event"), action.get("version")
                study = action.get("comparison") or {}
                if event == "approved" and version and study.get("passed") is True:
                    if (study["gain"] >= MIN_GAIN and study["opex"]["complete"]
                            and study["opex"]["incremental_cents"] >= 0
                            and sum(k != "未知" and v["days"] >= 10 and v["excess"] > 0
                                    for k,v in study["regimes"].items()) >= 2):
                        approved.add(version)
                if event == "rejected" and version:
                    approved.discard(version)
                    if study and study.get("passed") is False:
                        result["invalid_rejected"] = row["seal"]
                if event == "promote" and version in approved and state["active"]["id"] == version:
                    result["improvement"] = row["seal"]
                if event == "rollback":
                    approved.discard(action.get("old"))
        if previous != book["head"] or seen != book["seq"]:
            raise ValueError("组合记录与检查点不符")
    return result


def shadow_checks(db, cohort):
    if not cohort:
        return {}
    row = sql(db, """SELECT p.policy,p.first_day,p.last_day,s.sha256,v.evidence FROM forward_plans p
        JOIN run_seals s ON p.run_id=s.run_id JOIN forward_verdicts v ON p.run_id=v.run_id
        WHERE p.run_id=?""",(cohort["run_id"],)).fetchone()
    if not row:
        return {}
    verdict = json.loads(row["evidence"])
    execution = verdict.get("forward_execution") or {}
    if not execution or execution.get("environment") != "REALTIME_SHADOW":
        return {}
    plan = json.loads(row["policy"])
    bound = plan["binding"]
    if (bound != execution["binding"] or bound["run"] != cohort["run_id"]
            or bound["seal"] != row["sha256"] or bound["version"] + 1 != cohort["version"]):
        raise ValueError("影子版本关联失败")
    from .data import sessions
    from .strategy_rules import encode
    from .validation_protocol import LONG_TERM
    days = sessions(row["first_day"], row["last_day"]).index.strftime("%Y-%m-%d").tolist()
    if len(days) != LONG_TERM or len(days) != plan["sessions"]:
        raise ValueError("终检窗口与登记期限不一致")
    head, count = digest(encode([cohort["run_id"], bound]).encode()), 0
    for r in sql(db, "SELECT day,body,seal,previous FROM validation_shadow WHERE run_id=? ORDER BY day",
                 (cohort["run_id"],)):
        if r["previous"] != head or count >= len(days) or r["day"] != days[count]:
            raise ValueError("影子账本缺少连续交易日")
        head = digest((head + r["body"]).encode())
        count += 1
        if r["seal"] != head or r["day"] > row["last_day"]:
            raise ValueError("影子账本摘要不符")
    if count != plan["sessions"] or head != execution["head"] or count != execution["sessions"]:
        raise ValueError("影子会话数或签章不符")
    tests = verdict.get("execution_checks") or {}
    if (verdict.get("passed") is True and execution["passed"] is True and not verdict["paper_vetoes"]
            and all(tests.get(k) is True for k in ("capacity_half","open_gap_100bp","one_session_late"))):
        return {"stress": head}
    return {}
