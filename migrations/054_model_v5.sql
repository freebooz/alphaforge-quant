CREATE TABLE IF NOT EXISTS model_requests (
    request_key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, job_id TEXT NOT NULL REFERENCES jobs(id),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS model_requests_identity ON model_requests(fingerprint);
CREATE TABLE IF NOT EXISTS model_experiments (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id), previous_run TEXT, created_at TEXT NOT NULL,
    hypothesis TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS model_shadow_books (
    cohort TEXT NOT NULL, day TEXT NOT NULL, frozen TEXT NOT NULL,
    body TEXT NOT NULL, sha TEXT NOT NULL, PRIMARY KEY(cohort,day)
);
