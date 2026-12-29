CREATE TABLE IF NOT EXISTS profit_queue (
 id TEXT PRIMARY KEY, backtest_id TEXT NOT NULL REFERENCES historical_runs(id),
 fingerprint TEXT NOT NULL, rule_version TEXT NOT NULL, config TEXT NOT NULL,
 created TEXT NOT NULL, changed TEXT NOT NULL, state TEXT NOT NULL, note TEXT NOT NULL,
 owner TEXT NOT NULL DEFAULT '', lease DOUBLE PRECISION NOT NULL DEFAULT 0,
 checkpoints TEXT NOT NULL DEFAULT '{}', attempts INTEGER NOT NULL, source TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS profit_active ON profit_queue(fingerprint) WHERE state IN ('waiting','running');
CREATE INDEX IF NOT EXISTS profit_pending ON profit_queue(state,created);
CREATE TABLE IF NOT EXISTS profit_evidence (
 validation_id TEXT PRIMARY KEY REFERENCES profit_queue(id), seal TEXT NOT NULL,
 completed TEXT NOT NULL, next_validation TEXT NOT NULL, summary TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS profit_feedback (
 id TEXT PRIMARY KEY, validation_id TEXT NOT NULL, strategy TEXT NOT NULL, center TEXT NOT NULL,
 task TEXT NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS profit_watch (
 run_id TEXT NOT NULL, day TEXT NOT NULL, state TEXT NOT NULL, body TEXT NOT NULL, created TEXT NOT NULL,
 PRIMARY KEY(run_id,day)
);
CREATE TABLE IF NOT EXISTS profit_triggers (
 topic TEXT NOT NULL, source_id TEXT NOT NULL, created TEXT NOT NULL, body TEXT NOT NULL,
 PRIMARY KEY(topic, source_id)
);
