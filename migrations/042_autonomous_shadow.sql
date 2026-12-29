CREATE TABLE IF NOT EXISTS automation_shadow_checks (
    signature TEXT PRIMARY KEY, version TEXT NOT NULL, release_id TEXT NOT NULL,
    summary TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
    generation INTEGER NOT NULL DEFAULT 0, lease DOUBLE PRECISION NOT NULL DEFAULT 0,
    result_id TEXT REFERENCES automation_evidence(id)
);
CREATE INDEX IF NOT EXISTS automation_shadow_pending ON automation_shadow_checks(version,status,lease);
