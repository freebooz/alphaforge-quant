"""Install a fixed, owner-only DDL routine. Runtime roles never receive CREATE."""

from pathlib import Path
from psycopg import sql


def install(db, grants):
    # Reuse the exact ledger DDL and least-privilege grants, including RLS.
    # No public search_path fallback, even when adding a new migration.
    base = Path(__file__).resolve().parents[1]
    ddl = [
        p.read_text(encoding="utf-8-sig")
        for p in sorted((base / "migrations").glob("*.sql"))
        if int(p.name[:3]) < 64
    ]
    ddl.extend(grants)
    body = (
        """
    DECLARE ns text;
    BEGIN
      IF actor !~ '^(owner|[0-9a-f]{32})$' OR code NOT IN ('CN','US','HK')
         OR (actor='owner' AND code='US') OR NOT EXISTS (
            SELECT 1 FROM public.ws_spaces s JOIN public.ws_users u ON u.id=s.uid
            JOIN public.ws_markets m ON s.market=m.market
            WHERE u.enabled=1 AND m.enabled=1 AND s.uid=actor AND s.market=code
            AND code=ANY(string_to_array(u.markets,','))
         ) THEN RAISE EXCEPTION 'invalid workspace'; END IF;
      ns := 'room_'||actor||'_'||lower(code);
      PERFORM pg_advisory_xact_lock(hashtext(ns));
      IF EXISTS (SELECT 1 FROM public.ws_rooms WHERE name=ns) AND NOT upgrading THEN
        RETURN;
      END IF;
      IF NOT EXISTS (SELECT FROM pg_namespace WHERE nspname=ns AND nspowner=current_user::regrole)
      THEN EXECUTE format('CREATE SCHEMA %I',ns); END IF;
      EXECUTE format('GRANT USAGE ON SCHEMA %I TO afq_api,afq_worker',ns);
      IF EXISTS (SELECT FROM pg_roles WHERE rolname='afq_scheduler') THEN
        EXECUTE format('GRANT USAGE ON SCHEMA %I TO afq_scheduler',ns);
      END IF;
      PERFORM set_config('search_path',quote_ident(ns)||',pg_temp',true);
      EXECUTE $definitions$"""
        + "\n".join(ddl)
        + """$definitions$;
      IF NOT EXISTS(SELECT 1 FROM public.ws_rooms WHERE name=ns) THEN
        EXECUTE 'UPDATE automation_state SET paused=1 WHERE id=1';
        INSERT INTO public.ws_rooms VALUES(actor,code,ns);
      END IF;
    END
    """
    )
    db.execute(
        sql.SQL("""CREATE OR REPLACE FUNCTION public.afq_provision(actor text,code text,upgrading boolean)
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS {}""").format(
            sql.Literal(body)
        )
    )
    db.execute(
        "REVOKE ALL ON FUNCTION public.afq_provision(text,text,boolean) FROM PUBLIC"
    )
    db.execute(
        "GRANT EXECUTE ON FUNCTION public.afq_provision(text,text,boolean) TO afq_api"
    )
    db.execute("GRANT SELECT ON ws_rooms TO afq_api")
    db.execute("""CREATE OR REPLACE VIEW public.afq_active_rooms AS
        SELECT r.* FROM ws_rooms r JOIN ws_users u ON u.id=r.uid JOIN ws_markets m ON m.market=r.market
        WHERE u.enabled=1 AND m.enabled=1 AND r.market=ANY(string_to_array(u.markets,','))""")
    db.execute("GRANT SELECT ON afq_active_rooms TO afq_api,afq_worker")
    if db.execute("SELECT 1 FROM pg_roles WHERE rolname='afq_scheduler'").fetchone():
        db.execute("GRANT SELECT ON afq_active_rooms TO afq_scheduler")
    db.execute(
        "SELECT public.afq_provision(uid,market,true) FROM public.afq_active_rooms"
    )
