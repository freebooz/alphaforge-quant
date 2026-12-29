CREATE TABLE IF NOT EXISTS center_ingestion_events (
 id TEXT PRIMARY KEY, at_ms BIGINT NOT NULL, provider TEXT NOT NULL, stream TEXT NOT NULL,
 kind TEXT NOT NULL, state TEXT NOT NULL, elapsed_ms BIGINT, downloaded BIGINT,
 added BIGINT, revised BIGINT, duplicates BIGINT, rejected BIGINT, received BIGINT,
 detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS center_events_time ON center_ingestion_events(at_ms,kind);
CREATE TABLE IF NOT EXISTS center_observation_keys (
 key_id TEXT PRIMARY KEY, content TEXT NOT NULL, category TEXT NOT NULL, stamp BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS center_observation_age ON center_observation_keys(category,stamp);
CREATE TABLE IF NOT EXISTS center_feed_state (
 feed TEXT PRIMARY KEY, stamp BIGINT NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS center_kpi_history (
 bucket BIGINT PRIMARY KEY, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS center_incidents (
 id TEXT PRIMARY KEY, stream TEXT NOT NULL, part_id TEXT NOT NULL,
 opened TEXT NOT NULL, changed TEXT NOT NULL, resolved TEXT,
 state TEXT NOT NULL, reason TEXT NOT NULL, evidence TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS center_incident_state ON center_incidents(state,changed);
CREATE INDEX IF NOT EXISTS center_review_lookup ON center_evaluations(reference,kind,stamp);
