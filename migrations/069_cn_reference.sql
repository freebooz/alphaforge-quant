CREATE TABLE IF NOT EXISTS ws_cn_reference (
 kind TEXT NOT NULL,
 symbol TEXT NOT NULL,
 asof_day TEXT NOT NULL,
 detail_key TEXT NOT NULL,
 payload TEXT NOT NULL,
 source TEXT NOT NULL,
 PRIMARY KEY(kind,symbol,asof_day,detail_key,source)
);
CREATE INDEX IF NOT EXISTS ws_cn_members ON ws_cn_reference(kind,detail_key,asof_day);
