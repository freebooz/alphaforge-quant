CREATE TABLE IF NOT EXISTS sim_accounts (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, mode TEXT NOT NULL,
    revision INTEGER NOT NULL, body TEXT NOT NULL, checksum TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sim_events (
    account TEXT NOT NULL REFERENCES sim_accounts(id), seq BIGINT NOT NULL,
    event_key TEXT NOT NULL, kind TEXT NOT NULL, symbol TEXT NOT NULL,
    order_id TEXT NOT NULL, occurred TEXT NOT NULL, recorded TEXT NOT NULL,
    body TEXT NOT NULL, PRIMARY KEY(account,seq), UNIQUE(account,event_key)
);
CREATE INDEX IF NOT EXISTS sim_timeline ON sim_events(account,order_id,seq);
CREATE INDEX IF NOT EXISTS sim_kind ON sim_events(account,kind,seq);
CREATE TABLE IF NOT EXISTS sim_requests (
    account TEXT NOT NULL, intent TEXT NOT NULL, fingerprint TEXT NOT NULL,
    response TEXT NOT NULL, PRIMARY KEY(account,intent)
);
CREATE TABLE IF NOT EXISTS sim_inbox (
    part TEXT PRIMARY KEY, received TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sim_arrival ON sim_inbox(received);
CREATE TABLE IF NOT EXISTS sim_faults (
    account TEXT PRIMARY KEY, reason TEXT NOT NULL, stamp TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sim_broker (
    client_id TEXT PRIMARY KEY, account TEXT NOT NULL, broker TEXT NOT NULL,
    status TEXT NOT NULL, ticket TEXT NOT NULL, receipt TEXT NOT NULL, changed TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sim_broker_reports (
    client_id TEXT NOT NULL, version TEXT NOT NULL, body TEXT NOT NULL, received TEXT NOT NULL,
    PRIMARY KEY(client_id,version)
);
CREATE TABLE IF NOT EXISTS sim_feedback (
    account TEXT NOT NULL, seq BIGINT NOT NULL, destination TEXT NOT NULL,
    payload TEXT NOT NULL, PRIMARY KEY(account,seq,destination)
);
