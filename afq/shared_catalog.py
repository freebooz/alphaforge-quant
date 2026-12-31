"""Read-only, market-scoped coverage of shared closes, separate from sealed evidence."""

import sqlite3
from fastapi import HTTPException
from . import jobs, rooms, security_master


def install(db):
    """Postgres: maintain exact coverage in the same transaction as immutable prices."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS public.ws_coverage (
            market text NOT NULL, symbol text NOT NULL, first_day text NOT NULL,
            last_day text NOT NULL, priced_days bigint NOT NULL,
            PRIMARY KEY (market,symbol)
        )
    """)
    # The migration runs on every release. Seed only once, with writes blocked
    # until the transition-table trigger and its initial contents commit together.
    db.execute("LOCK TABLE public.ws_prices IN SHARE ROW EXCLUSIVE MODE")
    if not db.execute("""SELECT 1 FROM pg_trigger WHERE tgrelid='public.ws_prices'::regclass
            AND tgname='ws_prices_inserted'""").fetchone():
        db.execute("""INSERT INTO public.ws_coverage
            SELECT market,symbol,min(day),max(day),count(*) FROM public.ws_prices
            GROUP BY market,symbol""")
    db.execute("""
        CREATE OR REPLACE FUNCTION public.afq_price_coverage() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
        BEGIN
          INSERT INTO public.ws_coverage AS c
          SELECT market,symbol,min(day),max(day),count(*) FROM added_prices
          GROUP BY market,symbol ORDER BY market,symbol
          ON CONFLICT(market,symbol) DO UPDATE SET
            first_day=least(c.first_day,excluded.first_day),
            last_day=greatest(c.last_day,excluded.last_day),
            priced_days=c.priced_days+excluded.priced_days;
          RETURN NULL;
        END $$""")
    db.execute("REVOKE ALL ON FUNCTION public.afq_price_coverage() FROM PUBLIC")
    db.execute("""CREATE OR REPLACE TRIGGER ws_prices_inserted AFTER INSERT ON public.ws_prices
        REFERENCING NEW TABLE AS added_prices FOR EACH STATEMENT
        EXECUTE FUNCTION public.afq_price_coverage()""")
    db.execute("GRANT SELECT ON public.ws_coverage TO afq_api")


def source(db):
    if isinstance(db, sqlite3.Connection):
        return """(SELECT market,symbol,min(day) first_day,max(day) last_day,
            count(*) priced_days FROM ws_prices GROUP BY market,symbol)"""
    return "ws_coverage"


def summary():
    if not rooms.bound.get():
        raise HTTPException(403, "请先选择交易市场")
    market = rooms.current.get().market
    venues = ("XSHG", "XSHE", "XBSE") if market=="CN" else (rooms.current.get().exchange,)
    filters = " OR ".join("stream_id LIKE ?" for _ in venues)
    with jobs.connect() as db:
        formal = dict(jobs.sql(db, f"""SELECT
            (SELECT count(*) FROM market_partitions WHERE {filters}) AS partitions,
            (SELECT count(*) FROM center_parts WHERE stream='archive') AS archives,
            (SELECT count(*) FROM center_evaluations) AS evaluations""", tuple(v+":%" for v in venues)).fetchone())
    preferred = {"CN": ("600000", "000001"), "US": ("AAPL", "MSFT"), "HK": ("00700", "00941")}
    with rooms.activate(rooms.DEFAULT), jobs.connect() as db:
        table = source(db)
        row = jobs.sql(db, f"""SELECT count(*) AS symbols,coalesce(sum(priced_days),0) AS bars,
            min(first_day) AS first_day,max(last_day) AS last_day
            FROM {table} WHERE market=?""", (market,)).fetchone()
        examples = jobs.sql(db, f"""SELECT symbol FROM {table} WHERE market=?
            ORDER BY CASE symbol WHEN ? THEN 0 WHEN ? THEN 1 ELSE 2 END,
            last_day DESC,priced_days DESC,symbol LIMIT 3""", (market, *preferred[market]))
        feeds = [dict(f) for f in jobs.sql(db, """SELECT symbol,checked,note
                 FROM ws_feeds WHERE market=? AND enabled=1 ORDER BY symbol""", (market,))]
        return dict(market=market, symbols=row["symbols"], bars=int(row["bars"]),feeds=feeds,
                    first_day=row["first_day"], last_day=row["last_day"],
                    examples=[r["symbol"] for r in examples], **formal)


def normalize(code, market):
    value = code.strip().upper()
    if market == "CN" and value.endswith((".SH", ".SZ", ".BJ")):
        return value[:-3]
    return value


def coverage(q, page, size, etf, sort):
    if not rooms.bound.get():
        raise HTTPException(403, "请先选择交易市场")
    market = rooms.current.get().market
    fields = {"code":"c.symbol", "first_day":"c.first_day", "last_day":"c.last_day",
              "priced_days":"c.priced_days", "exchange":"p.exchange", "asset":"p.asset"}
    key = sort.removeprefix("-") or "code"
    if key not in fields:
        raise HTTPException(422, "共享日线不支持该排序字段")
    direction = "DESC" if sort.startswith("-") else "ASC"
    args = [market]
    where = "c.market=?"
    if etf:
        where += " AND p.asset='ETF'"
    if q.strip():
        hints = [normalize(v, market) for v in security_master.hints(q)]
        where += " AND (c.symbol LIKE ?"
        args.append("%" + normalize(q, market).replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%")
        where += " ESCAPE '!'"
        if hints:
            where += " OR c.symbol IN (" + ",".join("?" for _ in hints) + ")"
            args.extend(hints)
        where += ")"
    with rooms.activate(rooms.DEFAULT), jobs.connect() as db:
        table = source(db)
        join = """ JOIN ws_prices p ON p.market=c.market AND p.symbol=c.symbol
               AND p.day=c.last_day"""
        # Page the compact index before looking up each instrument's latest metadata.
        early = etf or fields[key].startswith("p.")
        relation = f" FROM {table} c" + (join if early else "") + " WHERE " + where
        total = jobs.sql(db, "SELECT count(*) AS n" + relation, args).fetchone()["n"]
        order = f" ORDER BY {fields[key]} {direction}, c.symbol"
        if early:
            query = "SELECT c.*,p.exchange,p.asset" + relation + order + " LIMIT ? OFFSET ?"
        else:
            query = ("SELECT c.*,p.exchange,p.asset FROM (SELECT c.*" + relation + order
                     + " LIMIT ? OFFSET ?) c" + join + order)
        items = [dict(r) for r in jobs.sql(db, query, (*args, size, page*size))]
    aliases = {normalize(k, market): v[0] for k,v in security_master.NAMES.items()}
    for row in items:
        code = row.pop("symbol")
        row.update(code=code, alias=aliases.get(code), identity_status="市场共享日线",
                   etf="Y" if row["asset"]=="ETF" else "N")
    return dict(total=total, items=items, shared=True)
