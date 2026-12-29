CREATE TABLE IF NOT EXISTS sim_recovery (
 account TEXT NOT NULL REFERENCES sim_accounts(id), part TEXT NOT NULL,
 received TEXT NOT NULL, payload TEXT NOT NULL, reason TEXT NOT NULL,
 attempts INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(account,part)
);
CREATE INDEX IF NOT EXISTS sim_recovery_sequence ON sim_recovery(account,received,part);
CREATE TABLE IF NOT EXISTS sim_outbox (
 account TEXT NOT NULL, seq BIGINT NOT NULL, destination TEXT NOT NULL,
 body TEXT NOT NULL, published TEXT, attempts INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(account,seq,destination),
 FOREIGN KEY(account,seq) REFERENCES sim_events(account,seq)
);
CREATE INDEX IF NOT EXISTS sim_pending_feedback ON sim_outbox(account,seq) WHERE published IS NULL;
CREATE TABLE IF NOT EXISTS sim_actions (
 source_id TEXT NOT NULL, revision TEXT NOT NULL, symbol TEXT NOT NULL,
 effective TEXT NOT NULL, received TEXT NOT NULL, body TEXT NOT NULL,
 PRIMARY KEY(source_id,revision)
);
CREATE INDEX IF NOT EXISTS sim_effective_actions ON sim_actions(symbol,effective,received);
CREATE INDEX IF NOT EXISTS sim_symbol_history ON sim_events(account,symbol,seq);
CREATE TABLE IF NOT EXISTS sim_invalid_batches (
 part TEXT PRIMARY KEY, received TEXT NOT NULL, payload TEXT NOT NULL,
 reason TEXT NOT NULL, isolated_at TEXT NOT NULL
);
