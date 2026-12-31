CREATE TABLE IF NOT EXISTS ws_rooms (
 uid TEXT NOT NULL, market TEXT NOT NULL,
 name TEXT NOT NULL UNIQUE,
 PRIMARY KEY(uid,market), FOREIGN KEY(uid,market) REFERENCES ws_spaces(uid,market)
);
