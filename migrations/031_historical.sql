CREATE TABLE IF NOT EXISTS historical_runs (
 id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, config TEXT NOT NULL, plan TEXT NOT NULL,
 created TEXT NOT NULL, changed TEXT NOT NULL, started TEXT, state TEXT NOT NULL, note TEXT NOT NULL,
 priority INTEGER NOT NULL, owner TEXT NOT NULL DEFAULT '', lease DOUBLE PRECISION NOT NULL DEFAULT 0,
 progress INTEGER NOT NULL DEFAULT 0, checkpoints TEXT NOT NULL DEFAULT '{}', seal TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS historical_queue ON historical_runs(state,priority,created);
CREATE UNIQUE INDEX IF NOT EXISTS historical_active ON historical_runs(fingerprint)
 WHERE state IN ('queued','running','paused');
CREATE TABLE IF NOT EXISTS historical_evidence (
 run_id TEXT PRIMARY KEY REFERENCES historical_runs(id), fingerprint TEXT NOT NULL,
 seal TEXT NOT NULL, created TEXT NOT NULL, feedback TEXT NOT NULL
);
