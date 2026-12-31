"""Only the migration container receives the database owner's password."""

import os
from psycopg import sql


class LedgerGrants:
    """Collect only grants on business tables, never role credentials."""
    def __init__(self, db):
        self.db=db
        self.commands=[]

    def execute(self, statement, *args):
        result=self.db.execute(statement,*args)
        text=statement if isinstance(statement,str) else statement.as_string(self.db)
        if text.startswith(("GRANT ","REVOKE ","ALTER TABLE validation_reviews","DO $$")):
            if "ON SCHEMA" not in text and " ON ws_" not in text:
                self.commands.append(text.replace("schemaname='public'","schemaname=current_schema()")+";")
        return result


def configure(db):
    db=LedgerGrants(db)
    from automation.roles import grant_scheduler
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
    db.execute("GRANT SELECT,INSERT,UPDATE ON ai_services,ai_requests TO afq_api")
    db.execute("GRANT SELECT,INSERT ON ai_reviews,ai_audit TO afq_api")
    db.execute("GRANT SELECT ON ai_services,ai_requests TO afq_worker")
    db.execute("GRANT SELECT,INSERT ON business_events TO afq_api")
    db.execute("GRANT SELECT,INSERT ON strategy_versions TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE(enabled,revision) ON strategy_mandates TO afq_api")
    db.execute("GRANT SELECT ON strategy_mandates TO afq_worker")
    db.execute("GRANT SELECT,INSERT,UPDATE ON strategy_books TO afq_worker")
    db.execute("GRANT SELECT,INSERT ON strategy_sessions TO afq_worker")
    db.execute("GRANT SELECT ON strategy_books,strategy_sessions TO afq_api")
    grant_scheduler(db)
    db.execute("GRANT SELECT,INSERT,UPDATE ON ws_roles,ws_orders,ws_feeds,ws_users,ws_spaces,ws_tasks,ws_markets TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE ON ws_cn_selection TO afq_api")
    db.execute("GRANT SELECT ON ws_cn_selection TO afq_worker")
    db.execute("GRANT SELECT,INSERT ON ws_prices,ws_records,ws_imports,ws_cn_reference TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE ON sim_accounts TO afq_api")
    db.execute("GRANT SELECT,INSERT ON sim_events,sim_feedback,sim_requests TO afq_api")
    db.execute("GRANT SELECT,INSERT,DELETE ON sim_inbox TO afq_api")
    db.execute("GRANT SELECT,INSERT,DELETE ON sim_faults TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE,DELETE ON sim_recovery TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE ON sim_outbox TO afq_api")
    db.execute("GRANT SELECT,INSERT ON sim_actions TO afq_api,afq_worker")
    db.execute("GRANT SELECT,INSERT ON sim_invalid_batches TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE ON sim_broker TO afq_api")
    db.execute("GRANT SELECT,INSERT ON sim_broker_reports TO afq_api")
    db.execute("GRANT SELECT ON strategy_versions,automation,paper_stop TO afq_worker")
    db.execute("GRANT SELECT,INSERT,UPDATE ON strategy_runs,strategy_schedule TO afq_api,afq_worker")
    db.execute("GRANT SELECT ON strategy_evidence TO afq_api")
    db.execute("REVOKE INSERT,UPDATE,DELETE ON model_event_calls,model_event_results,model_event_trials FROM afq_api")
    db.execute("GRANT SELECT ON model_event_calls,model_event_results,model_event_trials TO afq_api")
    db.execute("GRANT SELECT,INSERT ON model_event_calls,model_event_results,model_event_trials TO afq_worker")
    db.execute("GRANT SELECT ON paper_days,paper_forecasts,paper_actuals TO afq_worker")
    db.execute("GRANT SELECT,INSERT ON model_requests,model_experiments TO afq_api")
    db.execute("GRANT SELECT ON model_requests,model_experiments TO afq_worker")
    db.execute("GRANT SELECT ON model_shadow_books TO afq_api")
    db.execute("GRANT SELECT,INSERT ON model_shadow_books TO afq_worker")
    db.execute("GRANT SELECT ON model_training_epochs TO afq_api")
    db.execute("GRANT INSERT ON model_training_epochs TO afq_worker")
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
    db.execute("GRANT SELECT,INSERT ON validation_shadow,validation_reviews TO afq_api")
    db.execute("GRANT SELECT,INSERT ON validation_reviews TO afq_worker")
    # Workers append historical audits only. They cannot read a pending
    # shadow ledger or issue an account renewal.
    db.execute("ALTER TABLE validation_reviews ENABLE ROW LEVEL SECURITY")
    db.execute("""DO $$ BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname='public'
                       AND tablename='validation_reviews' AND policyname='validation_phases') THEN
            CREATE POLICY validation_phases ON validation_reviews
              USING (current_user='afq_api' OR phase='HISTORICAL_RESEARCH')
              WITH CHECK ((current_user='afq_worker' AND phase='HISTORICAL_RESEARCH')
                  OR (current_user='afq_api' AND phase IN ('REALTIME_SHADOW','REALTIME_PAPER')));
        END IF;
    END $$""")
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
    db.execute("GRANT SELECT ON trial_counters TO afq_api")
    db.execute("GRANT INSERT ON trial_attempts,trial_registry TO afq_worker")
    db.execute("GRANT INSERT ON run_seals,model_registry TO afq_worker")
    db.execute("GRANT UPDATE ON model_registry TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE ON automation,market_checks TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE ON free_daily_checks TO afq_api")
    db.execute("GRANT SELECT,INSERT ON free_daily_prices TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE ON center_tasks,center_budget,center_config TO afq_api")
    db.execute("GRANT SELECT,INSERT ON center_parts,center_impacts TO afq_api")
    db.execute("GRANT SELECT,INSERT ON center_reviews,center_dependencies,center_evaluations,center_identities TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE ON center_demands TO afq_api")
    db.execute("GRANT SELECT,INSERT,UPDATE ON center_incidents,center_feed_state,center_observation_keys TO afq_api")
    db.execute("GRANT SELECT,INSERT,DELETE ON center_ingestion_events,center_kpi_history TO afq_api")
    db.execute("GRANT DELETE ON center_observation_keys TO afq_api")
    db.execute("GRANT SELECT ON center_incidents TO afq_worker")
    db.execute("GRANT SELECT ON center_demands,center_reviews,center_dependencies,center_evaluations,center_identities TO afq_worker")
    db.execute("GRANT INSERT ON center_dependencies TO afq_worker")
    db.execute("GRANT SELECT ON center_config,center_parts,center_impacts TO afq_worker")
    db.execute("GRANT SELECT,INSERT ON daily_feed,archive_receipts TO afq_api")
    db.execute("GRANT SELECT,INSERT ON factor_versions TO afq_api")
    db.execute("GRANT SELECT ON factor_versions TO afq_worker")
    db.execute("GRANT SELECT ON factor_forecasts,factor_settlements TO afq_api")
    db.execute("GRANT SELECT,INSERT ON factor_forecasts,factor_settlements TO afq_worker")
    db.execute("GRANT SELECT,INSERT,UPDATE ON factor_studies,factor_policy,factor_needs TO afq_api,afq_worker")
    db.execute("GRANT SELECT,INSERT,UPDATE ON paper_accounts TO afq_api")
    db.execute("GRANT SELECT,INSERT ON path_pending,path_actuals TO afq_api")
    db.execute("GRANT SELECT,UPDATE ON paper_stop TO afq_api")
    db.execute("GRANT SELECT,UPDATE ON runtime_system,runtime_trade TO afq_api")
    db.execute("GRANT SELECT,UPDATE(version) ON runtime_system TO afq_worker")
    db.execute("GRANT UPDATE(lease) ON jobs TO afq_api")
    db.execute("GRANT UPDATE(state,owner,lease,note,changed) ON profit_queue TO afq_api")
    db.execute(
        "GRANT SELECT,INSERT ON paper_days,paper_forecasts,paper_actuals TO afq_api"
    )

    from . import shared_catalog
    shared_catalog.install(db.db)
    from .room_schema import install
    install(db.db,db.commands)
