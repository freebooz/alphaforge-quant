"""Causal CN factor panels. No implicit market proxies or future fills."""

import re
import numpy as np
import pandas as pd
from .cn_factor_catalog import GROUPS

ALL = frozenset(sum(GROUPS.values(), []))


def rank(x):
    return x.rank(axis=1, pct=True)


def ts(x, n):
    return x.rolling(n).rank(pct=True)


def corr(x, y, n):
    return x.rolling(n).corr(y)


def cov(x, y, n):
    return x.rolling(n).cov(y)


def decay(x, n):
    w = np.arange(1, n + 1, dtype=float)
    return sum(x.shift(i) * w[-1 - i] for i in range(n)) / w.sum()


def clean(x):
    return x.replace([np.inf, -np.inf], np.nan)


def alpha(k, p):
    c, o, low, h, v = [p[n] for n in ("close", "open", "low", "high", "volume")]
    r = c.pct_change(fill_method=None)
    d = c.diff()
    a = v.rolling(20).mean()
    if k == 1:
        t = c.where(r >= 0, r.rolling(20).std()) ** 2
        return rank(t.rolling(5).apply(np.argmax, raw=True)) - 0.5
    if k == 2:
        return -corr(rank(np.log(v.where(v > 0)).diff(2)), rank(c / o - 1), 6)
    if k == 3:
        return -corr(rank(o), rank(v), 10)
    if k == 4:
        return -ts(rank(low), 9)
    if k == 6:
        return -corr(o, v, 10)
    if k == 7:
        return (
            (-ts(c.diff(7).abs(), 60) * np.sign(c.diff(7)))
            .where(v > a, -1)
            .where(a.notna())
        )
    if k == 8:
        return -rank((o.rolling(5).sum() * r.rolling(5).sum()).diff(10))
    if k in (9, 10):
        n = 5 if k == 9 else 4
        x = d.where((d.rolling(n).min() > 0) | (d.rolling(n).max() < 0), -d).where(
            d.rolling(n).count() == n
        )
        return x if k == 9 else rank(x)
    if k == 12:
        return -np.sign(v.diff()) * d
    if k in (13, 16):
        return -rank(cov(rank(c if k == 13 else h), rank(v), 5))
    if k == 14:
        return -rank(r.diff(3)) * corr(o, v, 10)
    if k == 15:
        return -rank(corr(rank(h), rank(v), 3)).rolling(3).sum()
    if k == 17:
        return -rank(ts(c, 10)) * rank(d.diff()) * rank(ts(v / a, 5))
    if k == 18:
        return -rank((c - o).abs().rolling(5).std() + c - o + corr(c, o, 10))
    if k == 19:
        return -np.sign(c.diff(7)) * (1 + rank(1 + r.rolling(250).sum()))
    if k == 20:
        return -rank(o - h.shift()) * rank(o - c.shift()) * rank(o - low.shift())
    if k == 22:
        return -corr(h, v, 5).diff(5) * rank(c.rolling(20).std())
    if k == 23:
        return (
            (-h.diff(2))
            .where(h > h.rolling(20).mean(), 0)
            .where(h.rolling(20).count() == 20)
        )
    if k == 33:
        return rank(o / c - 1)
    if k == 34:
        return rank(2 - rank(r.rolling(2).std() / r.rolling(5).std()) - rank(d))
    if k == 52:
        return (
            -low.rolling(5).min().diff(5)
            * rank((r.rolling(240).sum() - r.rolling(20).sum()) / 220)
            * ts(v, 5)
        )
    if k == 53:
        return -((2 * c - low - h) / (c - low)).diff(9)
    if k == 54:
        return -(low - c) * (o / c) ** 5 / (low - h)
    if k == 101:
        return (c - o) / (h - low + 0.001)
    w = p["turnover"] / v
    if k == 5:
        return -rank(o - w.rolling(10).mean()) * rank(c - w).abs()
    if k == 11:
        return (rank((w - c).rolling(3).max()) + rank((w - c).rolling(3).min())) * rank(
            v.diff(3)
        )
    if k == 25:
        return rank(-r * a * w * (h - c))
    if k == 41:
        return np.sqrt(h * low) - w
    if k == 57:
        return -(c - w) / decay(rank(c.rolling(30).apply(np.argmax, raw=True) + 1), 2)
    raise ValueError(k)


def compute(name, p):
    if name not in ALL:
        raise ValueError(name)
    c = p["close"]
    r = c.pct_change(fill_method=None)
    if name.startswith("alpha101_"):
        return alpha(int(name.split("_")[1]), p)
    m = re.fullmatch(
        r"(return|return_std|high_low|sharpe|adjusted_sharpe|avg_turnover|std_turnover)_(\d+)d",
        name,
    )
    if m:
        op, num = m.groups()
        n = int(num)
        if op == "return":
            return c.pct_change(n, fill_method=None)
        if op == "return_std":
            return r.rolling(n).std()
        if op == "high_low":
            return c.rolling(n).max() / c.rolling(n).min()
        if op.endswith("sharpe"):
            return r.rolling(n).mean() / r.rolling(n).std() ** (
                4 if op.startswith("adjusted") else 1
            )
        roll = p["turn"].rolling(n)
        return roll.mean() if op.startswith("avg") else roll.std()
    if name == "log_price":
        return np.log(c)
    if name == "ma_20d":
        return c.rolling(20).mean()
    if name == "amount_ma_20d":
        return p["turnover"].rolling(20).mean()
    if name in ("MACD", "dif", "dea"):
        dif = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
        dea = dif.ewm(span=9, adjust=False).mean()
        return {"MACD": 2 * (dif - dea), "dif": dif, "dea": dea}[name]
    if name == "rsi":
        return 100 * r.clip(lower=0).rolling(14).sum() / r.abs().rolling(14).sum()
    if name == "days_down_up":

        def streak(s):
            x = np.sign(s)
            return x.groupby(x.ne(x.shift()).cumsum()).cumcount().where(x != 0, -1)

        return r.apply(streak)
    if name == "price_position_ir_60d":
        a = ((c - p["open"]) / (p["high"] - p["low"])).rolling(60)
        return a.mean() / a.std()
    if name == "price_dist":
        step = pd.DataFrame(
            np.where(c < 10, 1, np.where(c < 100, 10, 100)),
            index=c.index,
            columns=c.columns,
        )
        return (np.floor(c / step) + 1) * step - c
    if name == "days_beyond_upper_lower_21d":
        return (r.abs() >= 0.099).astype(float).where(r.notna()).rolling(21).sum()
    if name == "rsrs":
        slope = cov(p["low"], p["high"], 18) / p["low"].rolling(18).var()
        return (slope - slope.rolling(600).mean()) / slope.rolling(600).std()
    if name.startswith("bias_"):
        n, m = map(int, re.findall(r"\d+", name))

        def aggregate(w):
            z = p["turn"].rolling(w)
            return z.std() if "_std_" in name else z.mean()

        return aggregate(n) / aggregate(m) - 1
    if name == "sum_abs_rtn_amount_20d":
        return (r.abs() / p["turnover"]).rolling(20).sum()
    if name.startswith("turnover_ma"):
        a = p["turn"].rolling(20).mean()
        return a if name.endswith("_20d") else a / p["turn"].rolling(120).mean()
    if name == "small_cap_reversal_21d":
        return (1 - rank(p["circ_mv"])) * (1 - rank(c.pct_change(21, fill_method=None)))
    if name == "float_size":
        return -np.log(p["circ_mv"])
    if name in ("size", "nl_size"):
        size = np.log(p["mv"])
        if name == "size":
            return size
        x = size.sub(size.mean(axis=1), axis=0)
        y = (size**3).sub((size**3).mean(axis=1), axis=0)
        return y - x.mul((x * y).sum(axis=1) / (x * x).sum(axis=1), axis=0)
    m = re.fullmatch(
        r"(volume_alpha|volume_beta|alpha|beta|sigma|beta_consistency)_(\d+)d_(\d+)",
        name,
    )
    if m:
        kind, period, code = m.groups()
        n = int(period)
        vol = kind.startswith("volume")
        y = p["volume"].pct_change(fill_method=None) if vol else r
        x = p[("volume_" if vol else "index_") + code].pct_change(fill_method=None)
        beta = y.rolling(n).cov(x).div(x.rolling(n).var(), axis=0)
        if kind == "beta_consistency":
            return beta.rolling(60).std()
        if kind.endswith("beta"):
            return beta
        if kind == "sigma":
            return np.sqrt(
                (
                    y.rolling(n).var()
                    - beta**2 * x.rolling(n).var().to_numpy()[:, None]
                ).clip(lower=0)
            )
        return y.rolling(n).mean() - beta.mul(x.rolling(n).mean(), axis=0)
    if name in ("earnings_to_price", "book_to_market", "sales_to_market"):
        return (
            1
            / p[
                {
                    "earnings_to_price": "pe_ttm",
                    "book_to_market": "pb_mrq",
                    "sales_to_market": "ps_ttm",
                }[name]
            ]
        )
    if name == "dividend_yield_3y_avg":
        return p["cash"].rolling(756).sum() / 3 / c
    return p[name]


PORTABLE = sorted(
    (set(GROUPS["Alpha101"]) - {f"alpha101_{i}" for i in [5, 11, 25, 41, 57]})
    | {k for k in GROUPS["Momentum"] + GROUPS["Risk"] if not re.search(r"_\d{6}$", k)}
    | {"rsi", "price_dist"}
)


def tensor(panel, names, active):
    p = {
        k: panel[k].iloc[:, :-1].where(active)
        for k in ("open", "high", "low", "close", "volume")
    }
    result = []
    for name in names:
        a = clean(compute(name, p)).where(active)
        if not a.notna().any().any():
            raise ValueError("因子无有效值 " + name)
        result.append(a.to_numpy(dtype="float32"))
    return np.stack(result, axis=-1)
