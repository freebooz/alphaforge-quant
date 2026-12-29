CREATE TABLE IF NOT EXISTS automation_state (
 id INTEGER PRIMARY KEY, paused INTEGER NOT NULL DEFAULT 0, heartbeat TEXT, bridge TEXT,
 next_wake TEXT, reason TEXT NOT NULL DEFAULT '', version TEXT NOT NULL DEFAULT '',
 health_due DOUBLE PRECISION NOT NULL DEFAULT 0, resources TEXT NOT NULL DEFAULT '{}',
 evaluation TEXT, active_release TEXT, policy_hash TEXT NOT NULL DEFAULT ''
);
INSERT INTO automation_state(id) VALUES(1) ON CONFLICT(id) DO NOTHING;
CREATE TABLE IF NOT EXISTS automation_tasks (
 id TEXT PRIMARY KEY, iteration_id TEXT NOT NULL, fingerprint TEXT NOT NULL UNIQUE,
 parent TEXT REFERENCES automation_tasks(id), owner TEXT NOT NULL CHECK(owner IN ('AGENT_A','AGENT_B')),
 kind TEXT NOT NULL, priority TEXT NOT NULL, objective TEXT NOT NULL, contract TEXT NOT NULL,
 version TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
 attempts INTEGER NOT NULL DEFAULT 0, generation INTEGER NOT NULL DEFAULT 0,
 lease DOUBLE PRECISION NOT NULL DEFAULT 0, due DOUBLE PRECISION NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, checkpoint TEXT, result_id TEXT
);
CREATE INDEX IF NOT EXISTS automation_dispatch ON automation_tasks(status,priority,due);
CREATE UNIQUE INDEX IF NOT EXISTS automation_one_owner ON automation_tasks(owner) WHERE status IN ('CLAIMED','RUNNING','EVALUATING');
CREATE TABLE IF NOT EXISTS automation_events (
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, source TEXT NOT NULL, dedup TEXT NOT NULL UNIQUE,
 task_id TEXT, target TEXT, created_at TEXT NOT NULL, detail TEXT NOT NULL, processed TEXT
);
CREATE INDEX IF NOT EXISTS automation_pending ON automation_events(processed,created_at);
CREATE TABLE IF NOT EXISTS automation_runs (
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES automation_tasks(id), generation INTEGER NOT NULL,
 agent_id TEXT NOT NULL, workspace TEXT NOT NULL UNIQUE, session_id TEXT UNIQUE, pid BIGINT,
 started_at TEXT NOT NULL, heartbeat TEXT NOT NULL, ended_at TEXT, status TEXT NOT NULL,
 steps INTEGER NOT NULL DEFAULT 0, context_bytes INTEGER NOT NULL, context_digest TEXT NOT NULL,
 model TEXT, diagnostic TEXT, UNIQUE(task_id,generation)
);
CREATE TABLE IF NOT EXISTS automation_usage (
 id TEXT PRIMARY KEY, account TEXT NOT NULL, day TEXT NOT NULL, status TEXT NOT NULL,
 mode TEXT NOT NULL, reserved_micros BIGINT NOT NULL, confirmed_micros BIGINT,
 input_tokens BIGINT, cached_tokens BIGINT, output_tokens BIGINT, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS automation_spending ON automation_usage(day,account);
CREATE TABLE IF NOT EXISTS automation_evidence (
 id TEXT PRIMARY KEY, task_id TEXT, kind TEXT NOT NULL, created_at TEXT NOT NULL,
 body TEXT NOT NULL, previous TEXT NOT NULL UNIQUE, digest TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS automation_releases (
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL UNIQUE REFERENCES automation_tasks(id),
 status TEXT NOT NULL, digest TEXT NOT NULL, artifact TEXT NOT NULL, baseline TEXT NOT NULL,
 proof TEXT NOT NULL REFERENCES automation_evidence(id), previous TEXT,
 created_at TEXT NOT NULL, reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS automation_controls (
 id TEXT PRIMARY KEY, action TEXT NOT NULL, task_id TEXT, actor TEXT NOT NULL,
 created_at TEXT NOT NULL, processed TEXT
);
CREATE TABLE IF NOT EXISTS automation_regressions (
 id TEXT PRIMARY KEY, version TEXT NOT NULL, signature TEXT UNIQUE NOT NULL,
 created_at TEXT NOT NULL, lease DOUBLE PRECISION NOT NULL DEFAULT 0,
 generation INTEGER NOT NULL DEFAULT 0, finished TEXT, result TEXT
);
CREATE TABLE IF NOT EXISTS automation_health (
 bucket BIGINT PRIMARY KEY, observed DOUBLE PRECISION NOT NULL, since_time DOUBLE PRECISION NOT NULL,
 healthy INTEGER NOT NULL, worker_age BIGINT, stale_jobs INTEGER NOT NULL, bridge TEXT
);
