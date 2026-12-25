CREATE TABLE IF NOT EXISTS jobs (
 id TEXT PRIMARY KEY,
 job_key TEXT NOT NULL UNIQUE,
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 lease DOUBLE PRECISION NOT NULL DEFAULT 0,
 owner TEXT,
 state TEXT NOT NULL,
 note TEXT NOT NULL,
 params TEXT NOT NULL,
 run_id TEXT
);
CREATE INDEX IF NOT EXISTS queue_by_state ON jobs(state,created_at);
CREATE TABLE IF NOT EXISTS audit (
 at_utc TEXT NOT NULL,
 job_id TEXT NOT NULL,
 action TEXT NOT NULL,
 note TEXT NOT NULL
);
