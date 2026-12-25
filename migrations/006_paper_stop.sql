CREATE TABLE IF NOT EXISTS paper_stop (
    id INTEGER PRIMARY KEY CHECK (id=1),
    version INTEGER NOT NULL,
    frozen INTEGER NOT NULL CHECK (frozen IN (0,1)),
    reason TEXT NOT NULL
);
INSERT INTO paper_stop(id,version,frozen,reason) VALUES(1,0,0,'')
ON CONFLICT(id) DO NOTHING;
CREATE INDEX IF NOT EXISTS forecasts_by_model ON paper_forecasts(run_id,model,decision);
