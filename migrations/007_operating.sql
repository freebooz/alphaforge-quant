CREATE TABLE IF NOT EXISTS operating_statements (
    category TEXT NOT NULL,
    period TEXT NOT NULL,
    statement_id TEXT UNIQUE NOT NULL,
    bill_sha256 TEXT UNIQUE NOT NULL,
    digest TEXT UNIQUE NOT NULL,
    recorded_at TEXT NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY(category,period)
);
