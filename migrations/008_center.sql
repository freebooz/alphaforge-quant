CREATE TABLE IF NOT EXISTS center_config (
 id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL, settings TEXT NOT NULL, changed TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS center_tasks (
 key_id TEXT PRIMARY KEY, provider TEXT NOT NULL, payload TEXT NOT NULL, priority INTEGER NOT NULL,
 due DOUBLE PRECISION NOT NULL, interval_s INTEGER NOT NULL, owner TEXT NOT NULL DEFAULT '',
 lease DOUBLE PRECISION NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
 state TEXT NOT NULL, message TEXT NOT NULL DEFAULT '', checked TEXT, downloaded BIGINT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS center_due ON center_tasks(state,due,priority);
CREATE TABLE IF NOT EXISTS center_budget (
 provider TEXT NOT NULL, bucket TEXT NOT NULL, used INTEGER NOT NULL, PRIMARY KEY(provider,bucket)
);
CREATE TABLE IF NOT EXISTS center_parts (
 id TEXT PRIMARY KEY, stream TEXT NOT NULL, provider TEXT NOT NULL, revision INTEGER NOT NULL,
 sha TEXT NOT NULL, received TEXT NOT NULL, committed TEXT NOT NULL, rows_n BIGINT NOT NULL,
 manifest TEXT NOT NULL, UNIQUE(stream,revision)
);
CREATE INDEX IF NOT EXISTS center_received ON center_parts(stream,committed);
CREATE TABLE IF NOT EXISTS center_impacts (
 id TEXT PRIMARY KEY, stream TEXT NOT NULL, prior TEXT NOT NULL, consumers TEXT NOT NULL, stamp TEXT NOT NULL
);
