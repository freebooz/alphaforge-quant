import pytest
from afq.events_us import ACTIONS
from afq.execution import Ledger
from afq.dynamic_data import samples
from afq.dynamic_ledger import replay
from .test_dynamic import panel


def test_spins_keep_parent_and_fractional_sale_is_not_cash():
    actions = {a.symbol: a for a in ACTIONS}
    for sym, qty, whole, fraction in (
        ("BWA", 3, 0, "3/5"),
        ("DHR", 1, 0, "1/3"),
        ("CTVA", 3, 3, "0"),
        ("GE", 12, 3, "0"),
    ):
        c = actions[sym].claim(qty, True)
        assert (
            c["remaining"] == qty
            and c["whole"] == whole
            and c["fractional"] == fraction
        )
        assert "due_bill" in c["missing"] and c["receivable_cents"] is None
        assert not c["spendable_cents"] and c["paid"] is False


def test_cancel_only_once_and_no_payment_on_later_dates():
    a = ACTIONS[-1]
    b = Ledger(10000, 2)
    b.qty[1] = 30
    c = a.cancel(b, 1)
    assert c["gross_usd"] == "930.50000040" and b.receivable == 93050
    b.settle("2030-12-31")
    assert b.qty == [0, 0] and b.cash == 10000 and b.receivable == 93050 and not b.seen
    with pytest.raises(ValueError, match="注销"):
        a.cancel(b, 1)


def test_conflicting_post_cancel_quotes_stop_replay():
    from dataclasses import replace

    p = panel()
    m = samples(p)
    event = replace(ACTIONS[-1], day=str(p.dates[200].date()), symbol="A")
    with pytest.raises(ValueError, match="冲突"):
        replay(p, m, 161, 230, m.pool(), cash_exit=event)
    p.member[200:, 0] = False
    p.observed[200:, 0] = False
    m = samples(p)
    old = replay(p, m, 161, 230, m.pool())
    assert not old["complete"]
    result = replay(p, m, 161, 230, m.pool(), cash_exit=event)
    assert result["complete"] and "A" not in result["positions"]
    assert (
        result["nav_cents"][:39] == old["nav_cents"] and result["receivable_cents"] > 0
    )
