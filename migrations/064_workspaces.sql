CREATE TABLE IF NOT EXISTS ws_markets (
 market TEXT PRIMARY KEY, enabled INTEGER NOT NULL
);
INSERT INTO ws_markets VALUES ('CN',1),('US',1),('HK',1),('UK',0),('CA',0),('AU',0),('KR',0),('IN',0),('JP',0),('EU',0),('SG',0),
 ('CN_FUTURES',0),('GLOBAL_FUTURES',0),('FOREX',0),('CRYPTO',0)
 ON CONFLICT(market) DO NOTHING;
CREATE TABLE IF NOT EXISTS ws_users (
 id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, secret TEXT NOT NULL,
 enabled INTEGER NOT NULL, markets TEXT NOT NULL, quota INTEGER NOT NULL,
 last_market TEXT NOT NULL DEFAULT ''
);
INSERT INTO ws_users(id,name,secret,enabled,markets,quota) VALUES
 ('owner','@owner','',1,'CN,US,HK',3) ON CONFLICT(id) DO NOTHING;
CREATE TABLE IF NOT EXISTS ws_prices (
 market TEXT NOT NULL REFERENCES ws_markets, symbol TEXT NOT NULL, day TEXT NOT NULL, exchange TEXT NOT NULL, asset TEXT NOT NULL,
 price BIGINT NOT NULL CHECK(price>0), lot INTEGER NOT NULL CHECK(lot>0),
 source TEXT NOT NULL, PRIMARY KEY(market,symbol,day)
);
CREATE TABLE IF NOT EXISTS ws_imports (snapshot TEXT PRIMARY KEY, imported TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ws_spaces (
 uid TEXT NOT NULL REFERENCES ws_users, market TEXT NOT NULL REFERENCES ws_markets,
 portfolio TEXT NOT NULL, watch TEXT NOT NULL, PRIMARY KEY(uid,market)
);
CREATE TABLE IF NOT EXISTS ws_tasks (
 uid TEXT NOT NULL, market TEXT NOT NULL, kind TEXT NOT NULL,
 symbol TEXT NOT NULL, lookback INTEGER NOT NULL, state TEXT NOT NULL,
 checked DOUBLE PRECISION NOT NULL, note TEXT NOT NULL,
 PRIMARY KEY(uid,market,kind), FOREIGN KEY(uid,market) REFERENCES ws_spaces(uid,market)
);
CREATE TABLE IF NOT EXISTS ws_records (
 uid TEXT NOT NULL, market TEXT NOT NULL, id TEXT NOT NULL,
 kind TEXT NOT NULL, created TEXT NOT NULL, body TEXT NOT NULL,
 PRIMARY KEY(uid,market,id), FOREIGN KEY(uid,market) REFERENCES ws_spaces(uid,market)
);
CREATE INDEX IF NOT EXISTS ws_history ON ws_records(uid,market,created);
