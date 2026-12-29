CREATE TABLE IF NOT EXISTS validation_shadow (
    run_id TEXT NOT NULL, day TEXT NOT NULL, snapshot TEXT NOT NULL,
    previous TEXT NOT NULL, seal TEXT NOT NULL UNIQUE, body TEXT NOT NULL,
    PRIMARY KEY(run_id, day),
    FOREIGN KEY(run_id) REFERENCES forward_plans(run_id)
);
CREATE TABLE IF NOT EXISTS validation_reviews (
    run_id TEXT NOT NULL, day TEXT NOT NULL, phase TEXT NOT NULL,
    state TEXT NOT NULL, body TEXT NOT NULL, created TEXT NOT NULL,
    PRIMARY KEY(run_id, day, phase)
);
