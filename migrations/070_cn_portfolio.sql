CREATE TABLE IF NOT EXISTS ws_cn_selection (
 uid TEXT NOT NULL,
 market TEXT NOT NULL CHECK(market='CN'),
 names TEXT NOT NULL,
 updated TEXT NOT NULL,
 PRIMARY KEY(uid,market)
);
