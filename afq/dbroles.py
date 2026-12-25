"""Only the migration container receives the database owner's password."""

import os
from psycopg import sql


def configure(db):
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
    db.execute("GRANT INSERT,UPDATE(state,note,updated_at,owner) ON jobs TO afq_api")
    db.execute(
        "GRANT UPDATE(state,note,updated_at,owner,lease,run_id) ON jobs TO afq_worker"
    )
    for role in ("afq_api", "afq_worker"):
        db.execute(
            sql.SQL(
                "GRANT SELECT ON trial_registry,trial_attempts,forward_plans,forward_slots,forward_verdicts,feed_candidates,feed_choices,market_partitions TO {}"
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
    db.execute("GRANT SELECT,INSERT ON daily_feed,archive_receipts TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE ON paper_accounts TO afq_api")
    db.execute("GRANT SELECT,UPDATE ON paper_stop TO afq_api")
    db.execute(
        "GRANT SELECT,INSERT ON paper_days,paper_forecasts,paper_actuals TO afq_api"
    )
