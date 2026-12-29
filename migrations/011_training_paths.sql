CREATE TABLE IF NOT EXISTS path_pending (
 run_id TEXT NOT NULL, id TEXT NOT NULL, horizon INTEGER NOT NULL, due_index INTEGER NOT NULL,
 body TEXT NOT NULL, PRIMARY KEY(id,horizon)
);
CREATE INDEX IF NOT EXISTS path_due ON path_pending(run_id,due_index);
CREATE TABLE IF NOT EXISTS path_actuals (
 run_id TEXT NOT NULL, id TEXT NOT NULL, horizon INTEGER NOT NULL, body TEXT NOT NULL,
 PRIMARY KEY(id,horizon), FOREIGN KEY(id,horizon) REFERENCES path_pending(id,horizon)
);
CREATE INDEX IF NOT EXISTS path_by_run ON path_actuals(run_id,horizon);
