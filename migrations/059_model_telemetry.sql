CREATE TABLE IF NOT EXISTS model_training_epochs (
 job_id TEXT NOT NULL,
 attempt TEXT NOT NULL,
 step INTEGER NOT NULL,
 recorded_at TEXT NOT NULL,
 body TEXT NOT NULL,
 PRIMARY KEY(job_id,attempt,step)
);
