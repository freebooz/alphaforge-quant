CREATE TABLE IF NOT EXISTS ai_services (
    provider TEXT PRIMARY KEY, revision BIGINT NOT NULL, config TEXT NOT NULL,
    credential TEXT NOT NULL, enabled INTEGER NOT NULL, checked TEXT NOT NULL,
    models TEXT NOT NULL, health TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_audit (
    id TEXT PRIMARY KEY, stamp TEXT NOT NULL, actor TEXT NOT NULL,
    provider TEXT NOT NULL, action TEXT NOT NULL, revision BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS ai_audit_stamp ON ai_audit(stamp);
CREATE TABLE IF NOT EXISTS ai_requests (
    id TEXT PRIMARY KEY, started TEXT NOT NULL, provider TEXT NOT NULL,
    model TEXT NOT NULL, purpose TEXT NOT NULL, actor TEXT NOT NULL, revision BIGINT NOT NULL,
    prompt TEXT NOT NULL, evidence TEXT NOT NULL, reserved BIGINT NOT NULL,
    tariff TEXT NOT NULL, state TEXT NOT NULL, finished TEXT, elapsed_ms INTEGER,
    tokens BIGINT, cost BIGINT, result TEXT
);
CREATE INDEX IF NOT EXISTS ai_start ON ai_requests(provider,started);
CREATE TABLE IF NOT EXISTS ai_reviews (
    request_id TEXT PRIMARY KEY REFERENCES ai_requests(id),
    stamp TEXT NOT NULL, actor TEXT NOT NULL, verdict TEXT NOT NULL
);
