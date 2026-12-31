CREATE TABLE IF NOT EXISTS ws_feeds (
 market TEXT NOT NULL REFERENCES ws_markets, symbol TEXT NOT NULL, exchange TEXT NOT NULL,
 asset TEXT NOT NULL, lot INTEGER NOT NULL CHECK(lot>0), enabled INTEGER NOT NULL DEFAULT 1,
 due DOUBLE PRECISION NOT NULL DEFAULT 0, lease TEXT NOT NULL DEFAULT '',
 checked TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '等待采集',
 PRIMARY KEY(market,symbol)
);
INSERT INTO ws_feeds(market,symbol,exchange,asset,lot) VALUES
 ('CN','600000','XSHG','股票',100),('CN','000001','XSHE','股票',100),
 ('US','AAPL','XNAS','股票',1),('US','IBM','XNYS','股票',1),
 ('HK','00700','XHKG','股票',100),('HK','00005','XHKG','股票',400)
 ON CONFLICT(market,symbol) DO NOTHING;
CREATE INDEX IF NOT EXISTS ws_feeds_due ON ws_feeds(enabled,due);
CREATE TABLE IF NOT EXISTS ws_orders (
 uid TEXT NOT NULL,market TEXT NOT NULL,id TEXT NOT NULL,body TEXT NOT NULL,state TEXT NOT NULL,
 symbol TEXT NOT NULL,day TEXT NOT NULL,created TEXT NOT NULL,note TEXT NOT NULL,
 PRIMARY KEY(uid,market,id),FOREIGN KEY(uid,market) REFERENCES ws_spaces(uid,market)
);
CREATE UNIQUE INDEX IF NOT EXISTS ws_pending ON ws_orders(uid,market) WHERE state='pending';
