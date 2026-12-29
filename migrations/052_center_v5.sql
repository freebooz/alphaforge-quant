CREATE TABLE IF NOT EXISTS center_reviews (
 part_id TEXT PRIMARY KEY REFERENCES center_parts(id), checked TEXT NOT NULL,
 rules TEXT NOT NULL, result TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS center_demands (
 id TEXT PRIMARY KEY, origin TEXT NOT NULL, asset TEXT NOT NULL, target TEXT NOT NULL,
 purpose TEXT NOT NULL, priority INTEGER NOT NULL, state TEXT NOT NULL, evidence TEXT NOT NULL,
 created TEXT NOT NULL, changed TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS center_demand_rank ON center_demands(state,priority,changed);
CREATE TABLE IF NOT EXISTS center_dependencies (
 part_id TEXT NOT NULL, consumer TEXT NOT NULL, target TEXT NOT NULL, first_day TEXT NOT NULL,
 last_day TEXT NOT NULL, symbols TEXT NOT NULL, created TEXT NOT NULL,
 PRIMARY KEY(part_id,consumer,target)
);
CREATE TABLE IF NOT EXISTS center_evaluations (
 id TEXT PRIMARY KEY, stamp TEXT NOT NULL, kind TEXT NOT NULL,
 reference TEXT NOT NULL, evidence TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS center_eval_time ON center_evaluations(stamp);
CREATE TABLE IF NOT EXISTS center_identities (
 namespace TEXT NOT NULL, security_id TEXT NOT NULL, symbol TEXT NOT NULL, venue TEXT NOT NULL,
 status TEXT NOT NULL, part_id TEXT NOT NULL, known TEXT NOT NULL,
 PRIMARY KEY(namespace,security_id,part_id)
);
CREATE INDEX IF NOT EXISTS center_id_history ON center_identities(symbol,known);
