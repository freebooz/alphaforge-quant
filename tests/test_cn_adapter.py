"""Isolated, artificial exchange contract fixtures. No connection or research evidence."""

import pytest

from afq.cn_adapter import (
    FIELDS,
    Source,
    check_limit,
    collect,
    files,
    normalize,
    schedule,
)

DAY = "2024-06-03"
CUTOFF = "2024-06-03T15:10:00+08:00"


def payload(
    day=DAY, *, code="000001", status="open", action="none", ref="", close=1000, st="0"
):
    numbers = f"1000,1000,1050,950,{close},1200" if status == "open" else ",,,,,"
    text = ",".join(FIELDS) + "\n"
    text += f"{day},{code},main,1,{status},{st},12,{action},{ref},{numbers},{day}T15:05:00+08:00\n"
    return text.encode()


def contract(folder, feeds, **extra):
    kwargs = dict(
        market="XSHE",
        calendar_ref="XSHE-isolated",
        calendar_sessions=[DAY, "2024-06-04", "2024-06-05"],
        sessions={DAY: ["000001"]},
        version="1",
        sources=feeds,
    )
    return collect(folder, **dict(kwargs, **extra))


def test_multi_source_incremental_retry_and_restart(tmp_path):
    counts = {}

    def retry(day):
        counts[day] = counts.get(day, 0) + 1
        if counts[day] == 1:
            raise ConnectionError("fixture unavailable")
        return payload(day)

    local = tmp_path / "vendor"
    local.mkdir()
    days = [DAY, "2024-06-04"]
    (local / f"{DAY}.csv").write_bytes(payload())
    feeds = [
        Source("fixture-1", "test-only", retry),
        files("fixture-2", "test-only", local),
    ]
    first = contract(tmp_path, feeds)[0]
    assert first["proofs"][0]["attempts"] == 2 and not first["forward_eligible"]
    request = {d: ["000001"] for d in days}
    with pytest.raises(FileNotFoundError):
        contract(tmp_path, feeds, sessions=request)
    assert len(list(tmp_path.rglob("quarantine.json"))) == 1
    (local / f"{days[1]}.csv").write_bytes(payload(days[1]))
    result = contract(tmp_path, feeds, sessions=request)
    assert result[0] == first and len(result) == 2 and counts[DAY] == 2
    assert contract(tmp_path, feeds, sessions=request) == result
    path = next(tmp_path.rglob(f"{DAY}/0.csv"))
    path.write_bytes(b"altered")
    with pytest.raises(ValueError, match="断点"):
        contract(tmp_path, feeds)


def test_multisource_mismatch_license_calendar_and_pauses(tmp_path):
    feeds = [
        Source("a", "test-only", payload),
        Source("b", "test-only", lambda d: payload(d, close=1001)),
    ]
    with pytest.raises(ValueError, match="多源"):
        contract(tmp_path, feeds)
    assert not list(tmp_path.rglob("manifest.json"))
    with pytest.raises(ValueError, match="授权"):
        contract(tmp_path, [feeds[0], Source("b", "", payload)])
    with pytest.raises(ValueError, match="日历"):
        contract(tmp_path, feeds, calendar_ref="XSHG-isolated")
    with pytest.raises(ValueError, match="断档"):
        contract(tmp_path, feeds, sessions={DAY: ["000001"], "2024-06-05": ["000001"]})
    with pytest.raises(ValueError, match="不符"):
        normalize("XSHG", DAY, payload(), CUTOFF, ["000001"])
    with pytest.raises(ValueError, match="收盘"):
        normalize("XSHE", DAY, payload(), "2024-06-03T15:01:00+08:00", ["000001"])
    with pytest.raises(ValueError, match="除|公司行动"):
        normalize("XSHE", DAY, payload(action="ex"), CUTOFF, ["000001"])
    with pytest.raises(ValueError, match="量价"):
        normalize(
            "XSHE", DAY, payload().replace(b"open,0", b"halt,0"), CUTOFF, ["000001"]
        )


def test_rule_version_lot_tplusone_and_tax():
    row = normalize("XSHE", DAY, payload(), CUTOFF, ["000001"])[0]

    def verify(q, price=1000, record=row):
        return check_limit(
            record,
            q,
            price,
            held=250,
            bought_today=100,
            commission_ppm=250,
            minimum_fen=500,
        )

    for market in ("XSHE", "XSHG"):
        assert schedule(market, "main", "2026-07-03", True)["price_limit_pct"] == 5
        assert schedule(market, "main", "2026-07-06", True)["price_limit_pct"] == 10
    assert schedule("XSHE", "chinext", DAY, True)["price_limit_pct"] == 20
    with pytest.raises(ValueError, match="市场"):
        schedule("XSHG", "chinext", DAY, False)
    with pytest.raises(ValueError, match="覆盖"):
        schedule("XSHG", "star", "2008-12-09", False)
    assert verify(100)["stamp_fen"] == 0 and not verify(100)["executable"]
    assert verify(-150)["stamp_fen"] == 75 and verify(-100)["transfer_fen"] == 1
    with pytest.raises(ValueError, match="T"):
        verify(-200)
    with pytest.raises(ValueError, match="申报"):
        verify(150)
    with pytest.raises(ValueError, match="幅"):
        verify(100, 1100)
    with pytest.raises(ValueError, match="风险"):
        verify(100, record=dict(row, st=True))
    with pytest.raises(ValueError, match="交易日"):
        verify(100, record=dict(row, listing_session=3))
    star = dict(row, board="star", market="XSHG", symbol="688001")
    assert verify(201, record=star)["rules"]["minimum"] == 200
    with pytest.raises(ValueError, match="申报"):
        verify(199, record=star)
    halt = normalize("XSHE", DAY, payload(status="halt"), CUTOFF, ["000001"])[0]
    assert halt["close_fen"] is None
    with pytest.raises(ValueError, match="交易日"):
        verify(100, record=halt)
    ex = normalize(
        "XSHE", DAY, payload(action="ex", ref="test-cash-01"), CUTOFF, ["000001"]
    )[0]
    assert verify(100, record=ex)["hypothetical"]
