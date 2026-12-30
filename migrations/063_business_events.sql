CREATE TABLE IF NOT EXISTS business_events (
    seq BIGINT PRIMARY KEY, id TEXT NOT NULL UNIQUE, stage TEXT NOT NULL,
    stamp TEXT NOT NULL, signature TEXT NOT NULL, previous TEXT NOT NULL UNIQUE, body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS business_events_stage ON business_events(stage,seq);
