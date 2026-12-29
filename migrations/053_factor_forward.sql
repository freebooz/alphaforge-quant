CREATE TABLE IF NOT EXISTS factor_forecasts (
    study TEXT PRIMARY KEY, sid TEXT NOT NULL, issued TEXT NOT NULL,
    origin TEXT NOT NULL, entry TEXT NOT NULL, maturity TEXT NOT NULL,
    horizon INTEGER NOT NULL, seal TEXT NOT NULL,
    UNIQUE (sid,horizon)
);
CREATE TABLE IF NOT EXISTS factor_settlements (
    study TEXT PRIMARY KEY, sid TEXT NOT NULL, observed TEXT NOT NULL,
    result TEXT NOT NULL, sha TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS factor_due ON factor_forecasts(maturity);
