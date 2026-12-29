CREATE TABLE IF NOT EXISTS model_event_calls (
    id TEXT PRIMARY KEY, cache_key TEXT NOT NULL, attempt INTEGER NOT NULL,
    event_id TEXT NOT NULL, provider TEXT NOT NULL, symbol TEXT NOT NULL,
    part_id TEXT NOT NULL REFERENCES center_parts(id), row_n INTEGER NOT NULL,
    published TEXT NOT NULL, started TEXT NOT NULL, model TEXT NOT NULL,
    prompt TEXT NOT NULL, reserved BIGINT NOT NULL CHECK(reserved>0),
    tariff TEXT NOT NULL, UNIQUE(cache_key,attempt)
);
CREATE INDEX IF NOT EXISTS model_event_time ON model_event_calls(started);
CREATE INDEX IF NOT EXISTS model_event_symbol ON model_event_calls(symbol,started);
CREATE TABLE IF NOT EXISTS model_event_results (
    call_id TEXT PRIMARY KEY REFERENCES model_event_calls(id),
    finished TEXT NOT NULL, state TEXT NOT NULL, elapsed_ms INTEGER NOT NULL,
    input_tokens INTEGER, cached_tokens INTEGER, output_tokens INTEGER,
    cost BIGINT CHECK(cost>=0), body TEXT NOT NULL, sha TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS model_event_trials (
    forecast_id TEXT PRIMARY KEY REFERENCES paper_forecasts(id),
    call_id TEXT REFERENCES model_event_results(call_id),
    cohort TEXT NOT NULL, frozen TEXT NOT NULL, body TEXT NOT NULL, sha TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS model_event_cohort ON model_event_trials(cohort,frozen);
