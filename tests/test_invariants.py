import numpy as np
import pandas as pd
import pytest
from afq.data import sessions, asof, eligible
from afq.execution import Ledger, intent, execute, twr, xirr
from afq.research import gate


def test_revision():
    d = pd.DataFrame({"id": ["X", "X"], "available": [1, 8], "value": [100, 90]})
    assert asof(d, 5, ["id"]).value.iloc[0] == 100
    assert asof(d, 9, ["id"]).value.iloc[0] == 90


def test_time():
    cal = sessions("2026-11-25", "2026-12-28")
    assert str(cal.index[1].date()) == "2026-11-27"
    assert str(cal.index[20].date()) == "2026-12-24"
    close = cal.close.iloc[20]
    assert close.hour == 18
    ready = close + pd.Timedelta(minutes=5)
    assert not eligible(ready, close + pd.Timedelta(minutes=4))
    assert eligible(ready, ready)
    assert not eligible(ready, ready, overlap=True)


def test_risk():
    args = ([0, 0], [10000, 10000], 1000000)
    order = intent([0.15, 0], *args, 0.10)
    assert order.rejected and order.quantity == [0, 0]
    assert intent([0.1, 0.1], *args, None).rejected
    assert intent([0.1, 0.1], *args, 0.3, frozen=True).rejected
    assert intent([np.nan, 0.1], *args, 0.3).rejected


def test_costs():
    b = Ledger(1000000, 1)
    assert b.fill("a", 0, 10, 10010, 100)
    assert b.cash == 899800
    assert not b.fill("a", 0, 10, 10010, 100)
    assert b.fill("b", 0, -10, 10290, 100)
    assert b.cash == 1002600 and b.qty == [0]
    with pytest.raises(ValueError):
        b.fill("c", 0, -1, 100, 0)


def test_partial_restart():
    b = Ledger(100000, 1)
    b.fill("1", 0, 4, 10000, 0)
    back = Ledger.restore(b.dump())
    assert not back.fill("1", 0, 4, 10000, 0)
    back.fill("2", 0, 3, 10000, 0)
    assert back.qty == [7] and back.cash == 30000
    b.fill("3", 0, 6, 10000, 0)
    b.actions([2], [50])
    assert b.qty == [20] and b.nav([4950]) == 100000
    book = Ledger(1000000, 1)
    order = intent([0.1], [0], [10000], 1000000, 0.2)
    e = execute(book, order, [10000], [7], ["A"], "T1", "T0")[0]
    assert e["remaining_cancelled"] == 3 and book.qty == [7]


def test_cashflows():
    assert twr([(1000, 1100), (2000, 1900)]) == pytest.approx(0.045)
    assert xirr([(0, -1000), (365, 1100)]) == pytest.approx(0.1)
    assert xirr([(0, 100), (10, 20)]) is None


def test_no_auto_approval():
    assert gate(-0.03, 1, 0.1, 200, True)["status"] == "rejected"
    assert gate(0.05, 0.01, 0.1, 0, True)["status"] == "candidate"
    assert gate(0.05, 0.01, 0.1, 200, False)["status"] == "quarantined"
    assert gate(0.05, 0.01, 0.1, 200, True)["status"] == "review_required"
