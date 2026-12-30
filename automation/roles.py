"""Postgres rights: UI can request controls, only scheduler can append evidence."""

import os
from psycopg import sql


def grant_scheduler(db):
    tables = (
        "automation_state, automation_tasks, automation_events, automation_runs, "
        "automation_evidence, automation_releases, automation_usage, automation_controls"
    )
    db.execute("GRANT SELECT ON " + tables + " TO afq_api")
    db.execute(
        "GRANT SELECT ON automation_state,automation_evidence,automation_releases TO afq_worker"
    )
    db.execute("GRANT INSERT ON automation_controls TO afq_api")
    db.execute("GRANT SELECT,INSERT ON investment_goals,investment_reviews TO afq_api")
    password = os.getenv("AFQ_SCHEDULER_PASSWORD")
    if not password:
        return
    if len(password) < 32 or password in [
        os.getenv(k)
        for k in ("POSTGRES_PASSWORD", "AFQ_API_PASSWORD", "AFQ_WORKER_PASSWORD")
    ]:
        raise ValueError("调度器需独立的数据库凭据")
    if not db.execute(
        "SELECT 1 FROM pg_roles WHERE rolname='afq_scheduler'"
    ).fetchone():
        db.execute("CREATE ROLE afq_scheduler LOGIN")
    db.execute(
        sql.SQL(
            "ALTER ROLE afq_scheduler NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD {}"
        ).format(sql.Literal(password))
    )
    db.execute("GRANT USAGE ON SCHEMA public TO afq_scheduler")
    db.execute("GRANT SELECT,UPDATE(version) ON runtime_system TO afq_scheduler")
    db.execute("GRANT SELECT ON " + tables + " TO afq_scheduler")
    db.execute("""GRANT SELECT ON sim_accounts,sim_events,sim_faults,paper_stop,paper_forecasts,paper_actuals,
                paper_days,model_registry,trial_attempts,trial_registry,run_seals,profit_evidence,profit_watch,
                validation_reviews,historical_evidence,
                strategy_versions,strategy_evidence,forward_plans,forward_slots,jobs,feed_choices,feed_candidates,
                investment_goals,investment_reviews,forward_verdicts,validation_shadow,
                strategy_mandates,strategy_sessions,strategy_books
                TO afq_scheduler""")
    db.execute("GRANT INSERT ON automation_evidence,automation_events TO afq_scheduler")
    db.execute(
        "GRANT SELECT,INSERT,UPDATE ON automation_regressions,automation_health,automation_shadow_checks TO afq_scheduler"
    )
    db.execute(
        "GRANT UPDATE(processed) ON automation_events,automation_controls TO afq_scheduler"
    )
    db.execute("""GRANT INSERT,UPDATE ON automation_tasks,automation_usage,automation_state,automation_runs,
                automation_releases TO afq_scheduler""")
