CREATE TABLE IF NOT EXISTS strategy_versions (
    code TEXT NOT NULL, revision INTEGER NOT NULL, stamp TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY (code,revision)
);
CREATE TABLE IF NOT EXISTS strategy_runs (
    id TEXT PRIMARY KEY, created TEXT NOT NULL, changed TEXT NOT NULL, sid TEXT NOT NULL,
    cfg TEXT NOT NULL, state TEXT NOT NULL, note TEXT NOT NULL, owner TEXT NOT NULL DEFAULT '',
    lease DOUBLE PRECISION NOT NULL DEFAULT 0, seal TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL,
    elapsed DOUBLE PRECISION NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS strategy_dispatch ON strategy_runs(state,created);
CREATE TABLE IF NOT EXISTS strategy_schedule (
    id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL, config TEXT NOT NULL, version INTEGER NOT NULL
);
INSERT INTO strategy_schedule VALUES (1,0,'{}',0) ON CONFLICT(id) DO NOTHING;
CREATE TABLE IF NOT EXISTS strategy_evidence (
    id TEXT PRIMARY KEY, seal TEXT NOT NULL, stamped TEXT NOT NULL
);
