CREATE TABLE IF NOT EXISTS feed_candidates (
    stream_id TEXT NOT NULL, day TEXT NOT NULL, lane TEXT NOT NULL,
    source TEXT NOT NULL, received TEXT NOT NULL, sha256 TEXT NOT NULL, payload TEXT NOT NULL,
    proof TEXT, PRIMARY KEY(stream_id,day,lane),
    CHECK ((lane='archive' AND proof IS NOT NULL) OR (lane='timely' AND proof IS NULL))
);
INSERT INTO feed_candidates(stream_id,day,lane,source,received,sha256,payload,proof)
SELECT 'XNYS:D1:' || f.source, f.day, CASE WHEN a.day IS NULL THEN 'timely' ELSE 'archive' END,
       f.source, f.received, f.sha256, f.payload, a.body
FROM daily_feed f LEFT JOIN archive_receipts a ON f.day=a.day WHERE 1=1
ON CONFLICT(stream_id,day,lane) DO NOTHING;
CREATE TABLE IF NOT EXISTS feed_choices (
    stream_id TEXT NOT NULL, day TEXT NOT NULL, lane TEXT NOT NULL,
    sha256 TEXT NOT NULL, parent_id TEXT NOT NULL, chosen_at TEXT NOT NULL,
    PRIMARY KEY(stream_id,day)
);
CREATE TABLE IF NOT EXISTS trial_counters (
    family TEXT PRIMARY KEY, attempts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS trial_registry (
    job_id TEXT PRIMARY KEY, family TEXT NOT NULL, submitted_at TEXT NOT NULL,
    specification TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trial_attempts (
    run_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, started_at TEXT NOT NULL,
    protocol TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS attempts_job ON trial_attempts(job_id);
CREATE TABLE IF NOT EXISTS forward_plans (
    run_id TEXT PRIMARY KEY, family TEXT NOT NULL, registered_at TEXT NOT NULL,
    first_day TEXT NOT NULL, last_day TEXT NOT NULL, policy TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS forward_slots (
    family TEXT NOT NULL, day TEXT NOT NULL, run_id TEXT NOT NULL, PRIMARY KEY(family,day)
);
CREATE TABLE IF NOT EXISTS forward_verdicts (
    run_id TEXT PRIMARY KEY, reviewed_at TEXT NOT NULL, evidence TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS market_partitions (
    stream_id TEXT NOT NULL, day TEXT NOT NULL, revision INTEGER NOT NULL,
    digest TEXT NOT NULL, snapshot TEXT UNIQUE NOT NULL, manifest TEXT NOT NULL,
    PRIMARY KEY(stream_id,day,revision), UNIQUE(stream_id,day,digest)
);
