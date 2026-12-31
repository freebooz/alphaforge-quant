import numpy as np
import pandas as pd
import pytest
from fastapi import HTTPException
from afq import cn_lab


def test_local_cn_features():
    p = np.arange(1.0, 401) + np.sin(np.arange(400))
    d = pd.DataFrame(
        dict(
            close=p,
            open=p - 0.1,
            high=p + 0.3 + np.sin(p) * 0.01,
            low=p - 0.3,
            turnover=p * 100,
            volume=100,
            date=pd.date_range("2020-01-01", periods=len(p)).astype(str),
        )
    )
    names = ["return_5d", "ma_20d", "alpha101_101"]
    before = cn_lab.evaluate(d, names, True)
    assert before["metrics"][0]["value"] == pytest.approx(p[-1] / p[-6] - 1)
    assert before["metrics"][1]["value"] == pytest.approx(p[-20:].mean())
    assert before["metrics"][2]["value"] == pytest.approx(
        0.1 / (0.601 + np.sin(p[-1]) * 0.01)
    )
    assert set(names) <= set(cn_lab.available())
    d.loc[390:, "close"] += 50
    after = cn_lab.evaluate(d, names, True)
    assert before["weights"] == after["weights"]
    assert before["mae"] != after["mae"]
    with pytest.raises(ValueError):
        cn_lab.evaluate(d.head(50), names, True)


def test_cn_lab_requires_market():
    with pytest.raises(HTTPException):
        cn_lab.history()
    with pytest.raises(ValueError):
        cn_lab.Selection(names=["return_5d"], symbol="600000", uid="owner")
