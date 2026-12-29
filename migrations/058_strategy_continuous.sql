CREATE TABLE IF NOT EXISTS strategy_mandates (
    id TEXT PRIMARY KEY, study TEXT NOT NULL, mode TEXT NOT NULL,
    created TEXT NOT NULL, seed TEXT NOT NULL, enabled INTEGER NOT NULL,
    revision INTEGER NOT NULL, UNIQUE (study, mode)
);
CREATE TABLE IF NOT EXISTS strategy_books (
    id TEXT PRIMARY KEY, seq INTEGER NOT NULL, head TEXT NOT NULL, state TEXT NOT NULL,
    note TEXT NOT NULL, changed TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS strategy_sessions (
    portfolio TEXT NOT NULL, seq INTEGER NOT NULL, day TEXT NOT NULL,
    previous TEXT NOT NULL, seal TEXT NOT NULL, checkpoint TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY (portfolio,seq), UNIQUE(portfolio,day), UNIQUE(seal)
);
