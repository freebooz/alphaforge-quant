"""Only the migration container receives the database owner's password."""

import os
from psycopg import sql


def configure(db):
    # Grants for historical research are applied after role creation below.
    passwords = [os.environ[k] for k in ("AFQ_API_PASSWORD", "AFQ_WORKER_PASSWORD")]
    if len(set([*passwords, os.environ["POSTGRES_PASSWORD"]])) != 3 or any(
        len(p) < 24 for p in passwords
    ):
        raise ValueError("数据库服务凭据须独立配置")
    for user, password in zip(("afq_api", "afq_worker"), passwords, strict=True):
        identifier = sql.Identifier(user)
        if not db.execute(
            "SELECT 1 FROM pg_roles WHERE rolname=%s", (user,)
        ).fetchone():
            db.execute(sql.SQL("CREATE ROLE {} LOGIN").format(identifier))
        db.execute(
            sql.SQL(
                "ALTER ROLE {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD {}"
            ).format(identifier, sql.Literal(password))
        )
        db.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(identifier))
        db.execute(
            sql.SQL("GRANT SELECT ON jobs,audit,run_seals,model_registry TO {}").format(
                identifier
            )
        )
        db.execute(sql.SQL("GRANT INSERT ON audit TO {}").format(identifier))
    db.execute("GRANT SELECT,INSERT ON strategy_versions TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE ON sim_accounts TO afq_api")
    db.execute("GRANT SELECT,INSERT ON sim_events,sim_feedback,sim_requests TO afq_api")
    db.execute("GRANT SELECT,INSERT,DELETE ON sim_inbox TO afq_api")
    db.execute("GRANT SELECT,INSERT,DELETE ON sim_faults TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE,DELETE ON sim_recovery TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE ON sim_outbox TO afq_api")
    db.execute("GRANT SELECT,INSERT ON sim_actions TO afq_api,afq_worker")
    db.execute("GRANT SELECT,INSERT,UPDATE ON sim_broker TO afq_api")
    db.execute("GRANT SELECT,INSERT ON sim_broker_reports TO afq_api")
    db.execute("GRANT SELECT ON strategy_versions,automation,paper_stop TO afq_worker")
    db.execute("GRANT SELECT,INSERT,UPDATE ON strategy_runs,strategy_schedule TO afq_api,afq_worker")
    db.execute("GRANT SELECT ON strategy_evidence TO afq_api")
    db.execute("GRANT SELECT,INSERT ON strategy_evidence TO afq_worker")
    db.execute("GRANT SELECT,INSERT,UPDATE ON historical_runs TO afq_api,afq_worker")
    db.execute("GRANT SELECT ON historical_evidence TO afq_api")
    db.execute("GRANT SELECT,INSERT ON historical_evidence TO afq_worker")
    db.execute("GRANT SELECT,INSERT ON profit_queue TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE ON profit_queue TO afq_worker")
    db.execute("GRANT SELECT ON profit_evidence,profit_triggers TO afq_api")
    db.execute("GRANT SELECT,INSERT ON profit_evidence,profit_triggers TO afq_worker")
    db.execute("GRANT SELECT,INSERT ON profit_feedback TO afq_api,afq_worker")
    db.execute("GRANT SELECT,INSERT ON profit_watch TO afq_api")
    db.execute("GRANT SELECT ON profit_watch TO afq_worker")
    db.execute("GRANT INSERT,UPDATE(state,note,updated_at,owner) ON jobs TO afq_api")
    db.execute(
        "GRANT UPDATE(state,note,updated_at,owner,lease,run_id) ON jobs TO afq_worker"
    )
    for role in ("afq_api", "afq_worker"):
        db.execute(
            sql.SQL(
                "GRANT SELECT ON trial_registry,trial_attempts,forward_plans,forward_slots,forward_verdicts,feed_candidates,feed_choices,market_partitions,operating_statements TO {}"
            ).format(sql.Identifier(role))
        )
    db.execute(
        "GRANT INSERT ON trial_registry,forward_plans,forward_slots,forward_verdicts,feed_candidates,feed_choices,market_partitions TO afq_api"
    )
    db.execute("GRANT SELECT,INSERT,UPDATE ON trial_counters TO afq_worker")
    db.execute("GRANT INSERT ON trial_attempts,trial_registry TO afq_worker")
    db.execute("GRANT INSERT ON run_seals,model_registry TO afq_worker")
    db.execute("GRANT UPDATE ON model_registry TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE ON automation,market_checks TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE ON center_tasks,center_budget,center_config TO afq_api")
    db.execute("GRANT SELECT,INSERT ON center_parts,center_impacts TO afq_api")
    db.execute("GRANT SELECT ON center_config,center_parts,center_impacts TO afq_worker")
    db.execute("GRANT SELECT,INSERT ON daily_feed,archive_receipts TO afq_api")
    db.execute("GRANT SELECT,INSERT ON factor_versions TO afq_api")
    db.execute("GRANT SELECT ON factor_versions TO afq_worker")
    db.execute("GRANT SELECT,INSERT,UPDATE ON factor_studies,factor_policy,factor_needs TO afq_api,afq_worker")
    db.execute("GRANT SELECT,INSERT,UPDATE ON paper_accounts TO afq_api")
    db.execute("GRANT SELECT,INSERT ON path_pending,path_actuals TO afq_api")
    db.execute("GRANT SELECT,UPDATE ON paper_stop TO afq_api")
    db.execute(
        "GRANT SELECT,INSERT ON paper_days,paper_forecasts,paper_actuals TO afq_api"
    )
