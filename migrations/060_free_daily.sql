CREATE TABLE IF NOT EXISTS free_daily_checks (
    stream_id TEXT PRIMARY KEY, owner TEXT NOT NULL, next_try DOUBLE PRECISION NOT NULL,
    checked_at TEXT NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS free_daily_prices (
    stream_id TEXT NOT NULL, day TEXT NOT NULL, symbol TEXT NOT NULL,
    received TEXT NOT NULL, sha256 TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY(stream_id,day,symbol)
);
