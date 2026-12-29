import pytest
from afq import cn_intake
from afq.data import save, digest
from .test_cn_adapter import payload


def test_cn_calendar_checks_weekends_and_venues():
    for market in cn_intake.NOTICES:
        c = cn_intake.calendar_2026(market)
        assert "2026-01-05" in c and "2026-02-23" not in c and "2026-02-24" in c
        assert not set(c) & {
            "2026-05-04",
            "2026-06-19",
            "2026-09-25",
            "2026-10-02",
            "2026-10-10",
        }
    with pytest.raises(ValueError):
        cn_intake.calendar_2026("XNYS")


@pytest.mark.parametrize("market,symbol", [("XSHG", "600000"), ("XSHE", "000001")])
def test_grants_and_origins_must_be_evidenced(tmp_path, monkeypatch, market, symbol):
    monkeypatch.setattr(cn_intake, "utc", lambda: "2026-06-03T10:00:00Z")
    monkeypatch.setattr(cn_intake.cn_adapter, "utc", lambda: "2026-06-03T10:00:00Z")
    day = "2026-06-02"

    def fixture(name):
        f = tmp_path / name
        f.write_bytes(("test only " + name).encode())
        return dict(file=name, sha256=digest(f.read_bytes()))

    def source(name):
        folder = tmp_path / name
        folder.mkdir()
        b = payload(day, code=symbol)
        (folder / (day + ".csv")).write_bytes(b)
        return dict(
            name=name,
            publisher=name + "-publisher",
            origin=name + "-origin",
            folder=name,
            license=fixture(name + "-test-license"),
            rights=sorted(cn_intake.REQUIRED),
            markets=[market],
            use_from="2026-01-01",
            use_until="2026-12-31",
            history_from=day,
            history_until=day,
            daily_sha256={day: digest(b)},
        )

    a, b = source("test-a"), source("test-b")
    doc = dict(
        market=market,
        sessions={day: [symbol]},
        prepared_by="creator",
        reviewer="reviewer",
        approved=True,
        independent_origins=True,
        independence_review=fixture("mock-approval"),
        sources=[a, b],
    )
    path = tmp_path / "test.json"

    def check():
        save(path, doc)
        return cn_intake.intake(path, tmp_path / "out")

    rows = check()
    assert check() == rows and not rows[0]["forward_eligible"]
    b["origin"] = a["origin"].upper()
    with pytest.raises(ValueError, match="重复"):
        check()
    b["origin"] = "new"
    b["use_until"] = day
    with pytest.raises(ValueError, match="期限"):
        check()
    b["use_until"] = "2026-12-31"
    b["folder"] = "test-a"
    with pytest.raises(ValueError, match="物理文件"):
        check()
    b["folder"] = "test-b"
    (tmp_path / b["license"]["file"]).write_bytes(b"new")
    with pytest.raises(ValueError, match="摘要"):
        check()
    b["license"]["file"] = "../unrelated"
    with pytest.raises(ValueError, match="相对路径"):
        check()
