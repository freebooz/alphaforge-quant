CREATE TABLE IF NOT EXISTS investment_goals (
    revision INTEGER PRIMARY KEY, proposed TEXT NOT NULL, author TEXT NOT NULL,
    body TEXT NOT NULL, digest TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS investment_reviews (
    revision INTEGER PRIMARY KEY REFERENCES investment_goals(revision),
    reviewed TEXT NOT NULL, reviewer TEXT NOT NULL, digest TEXT NOT NULL,
    approved INTEGER NOT NULL CHECK(approved IN (0,1)), reason TEXT NOT NULL
);
