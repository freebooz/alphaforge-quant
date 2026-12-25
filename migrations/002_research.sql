CREATE TABLE IF NOT EXISTS run_seals (
    run_id TEXT PRIMARY KEY, sha256 TEXT NOT NULL, verified_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS model_registry (
    run_id TEXT PRIMARY KEY, state TEXT NOT NULL, version INTEGER NOT NULL, reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_accounts (
    run_id TEXT PRIMARY KEY, version INTEGER NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_days (
    run_id TEXT NOT NULL, day TEXT NOT NULL, snapshot TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY(run_id,day)
);
CREATE TABLE IF NOT EXISTS paper_forecasts (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, decision TEXT NOT NULL,
    symbol TEXT NOT NULL, model TEXT NOT NULL, body TEXT NOT NULL,
    UNIQUE(run_id,decision,symbol,model)
);
CREATE TABLE IF NOT EXISTS paper_actuals (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS paper_forecasts_run ON paper_forecasts(run_id,decision);
CREATE INDEX IF NOT EXISTS paper_actuals_run ON paper_actuals(run_id);
