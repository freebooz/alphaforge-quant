"""Seed a specific grant only in the temporary SQLite transaction of execution tests."""

import json
import sqlite3

from afq import trading_control


def paper_grant(db, uid, monkeypatch=None):
    assert isinstance(db, sqlite3.Connection)
    if not uid.startswith("daily-"):
        monkeypatch.setenv(
            "AFQ_DATA_GRANTS",
            json.dumps(
                {
                    "alpaca": dict(
                        evidence="synthetic execution test",
                        expires="2099-01-01T00:00:00Z",
                        uses=[
                            "local",
                            "retention",
                            "paper",
                            "risk",
                            "free",
                            "automated",
                        ],
                    )
                }
            ),
        )
    b = trading_control.account_book(db, uid)
    db.execute(
        """UPDATE runtime_trade SET version=version+1,mode='PAPER_ENABLED',
                account=?,session_id=?,binding=? WHERE id=1""",
        (uid, trading_control.SESSION, trading_control.binding(b)),
    )
