from contextlib import nullcontext
from datetime import date

import pandas as pd
import pytest
from fastapi import HTTPException

from afq import data_browser as browser


def test_daily_members_filter_by_session_and_index(tmp_path, monkeypatch):
    root = tmp_path / "shared" / "CN"
    root.mkdir(parents=True)
    pd.DataFrame({"idx": ["000300", "000905"], "day": ["2025-04-01"] * 2,
                  "symbol": ["000001", "000002"]}).to_parquet(
        root / "review-members-123456789012.parquet", index=False
    )
    monkeypatch.setattr(browser, "cn_only", nullcontext)
    monkeypatch.setattr(browser.jobs, "data_root", lambda: tmp_path)
    day = date(2025, 4, 1)
    result = browser.cn_research("members", "000300", day, None)
    assert result["research_only"] and len(result["items"]) == 1
    assert result["items"][0]["symbol"] == "000001"
    assert not browser.cn_research("members", "000300", date(2025, 4, 2), None)["items"]
    with pytest.raises(HTTPException):
        browser.cn_research("members", "000300", None, None)
    with pytest.raises(HTTPException):
        browser.cn_research("members", "000300", day, "aaaaaaaaaaaa")
