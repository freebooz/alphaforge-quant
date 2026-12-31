"""Quarterly local variants. Inputs are cumulative flows and period-end balances."""

import numpy as np
import pandas as pd
from .cn_matrix import GROUPS, rank, clean

ACCOUNT = set(GROUPS["Quality"] + GROUPS["Growth"] + GROUPS["Value"]) - {
    "earnings_to_price",
    "book_to_market",
    "sales_to_market",
    "dividend_yield_3y_avg",
}


def derive(frame):
    # Align absent quarters explicitly; never treat a missing report as zero.
    f = frame.copy()
    f["period"] = pd.to_datetime(f.stat).dt.to_period("Q")
    f = f.set_index(["symbol", "period"]).sort_index()
    periods = pd.period_range(
        f.index.levels[1].min(), f.index.levels[1].max(), freq="Q"
    )
    f = f.reindex(
        pd.MultiIndex.from_product(
            [f.index.levels[0], periods], names=["symbol", "period"]
        )
    )
    q = f.index.get_level_values(1).quarter

    def lag(s, n=1):
        return s.groupby(level=0).shift(n)

    def roll(s, n=4):
        return s.groupby(level=0).rolling(n).sum().droplevel(0)

    def yoy(s):
        return s / lag(s, 4) - 1

    def change(s):
        return s / lag(s) - 1

    def diff(s):
        return s - lag(s, 4)

    def field(k):
        return f[k] if k in f else pd.Series(np.nan, index=f.index)

    def flow(k):
        s = field(k)
        return s.where(q == 1, s - lag(s))

    def annual(s):
        return s.where(q == 4).groupby(level=0).ffill(limit=3)

    assets = field("TOTAL_ASSETS")
    equity = field("TOTAL_EQUITY")
    debt = field("TOTAL_LIABILITIES")
    inv = field("INVENTORY")
    cash = field("MONETARYFUNDS")
    cl = field("CURRENT_LIABILITIES")
    ar = field("ACCOUNTS_RECE")
    fixed = field("FIXED_ASSET")
    current = field("CURRENT_RATIO")
    quick = (field("CURRENT_ASSETS") - inv) / cl
    rev = flow("TOTAL_OPERATE_INCOME")
    cost = flow("OPERATE_COST")
    profit = flow("PARENT_NETPROFIT")
    op = flow("OPERATE_PROFIT")
    ocf = flow("NETCASH_OPERATE")
    tax = flow("INCOME_TAX")
    eps = flow("BASIC_EPS")
    gp = rev - cost
    r, p, g, o, cf = map(roll, [rev, profit, gp, op, ocf])
    roa = p / assets
    roe = p / equity
    de = debt / equity
    expenses = flow("SALE_EXPENSE") + flow("MANAGE_EXPENSE") + flow("FINANCE_EXPENSE")
    invt = roll(cost) / inv
    ratio = profit / rev
    ttm = roll(eps)
    out = dict(
        np_ttm_qoq=change(p),
        yoy_net_profit=yoy(profit),
        yoy_ocf=yoy(ocf),
        sa=diff(yoy(rev / field("SHARES"))),
        gross_margin_qoq=change(gp / rev),
        pa=diff(diff(roa)),
        yoy_roa=yoy(roa),
        yoy_net_asset=yoy(equity),
        yoy_revenue=yoy(rev),
        yoy_roe=yoy(roe),
        yoy_total_asset=yoy(assets),
        eaa=diff(yoy(eps)),
        eap=diff(diff(eps)),
        asset_growth_qoq=change(assets),
        peg_252d=ttm * yoy(ttm) * 100,
        debt_asset_ratio=debt / assets,
        eps_ttm=ttm,
        financial_leverage=assets / equity,
        gpm_ttm=g / r,
        icr=(flow("TOTAL_PROFIT") + flow("INTEREST_EXPENSE"))
        / flow("INTEREST_EXPENSE"),
        income_tax_yoy=yoy(tax),
        np_to_inventory_yoy=yoy(profit / inv),
        npm_q=ratio,
        ar_ap_to_revenue=(ar + field("ACCOUNTS_PAYABLE")) / r,
        asset_turnover=r / assets,
        delta_current_ratio=diff(current),
        delta_de=diff(de),
        gpm_q=gp / rev,
        cash_profit_ratio=cf / p,
        delta_opm=diff(o / r),
        eps_q=eps,
        eps_y=annual(ttm),
        delta_npm=diff(p / r),
        market_value_leverage=debt,
        npm_y=annual(p / r),
        opm_y=annual(o / r),
        quick_ratio=quick,
        delta_gpm=diff(g / r),
        gpm_y=annual(g / r),
        np_to_total_expenses_yoy=yoy(profit / expenses),
        np_to_deferred_tax_yoy=yoy(profit / field("DEFERRED_TAX")),
        roe_y=annual(roe),
        roa_q=profit / assets,
        gpm_qoq=change(gp / rev),
        delta_inventory_turnover=diff(invt),
        delta_roa=diff(roa),
        fixed_asset_turnover=r / fixed,
        npm_ttm=p / r,
        opm_ttm=o / r,
        receivable_turnover=r / ar,
        cfcr=cf / cl,
        delta_cash_ratio=diff(cash / cl),
        lra_yoy=yoy(field("LONG_RECEIVABLE")),
        np_to_fixed_assets_yoy=yoy(profit / fixed),
        np_to_salary_yoy=yoy(profit / field("SALARY_PAYABLE")),
        npm_q_qoq=change(ratio),
        npm_tsh=profit / ((equity + lag(equity)) / 2),
        npm_ttm_qoq=change(p / r),
        cash_ratio=cash / cl,
        current_ratio=current,
        de=de,
        delta_asset_turnover=diff(r / assets),
        delta_quick_ratio=diff(quick),
        delta_roe=diff(roe),
        inventory_turnover=invt,
        roa_ttm=roa,
        roe_ttm=roe,
        roe_ttm_lag63d=roe,
        tax_surcharge_yoy=yoy(flow("OPERATE_TAX_ADD")),
        equity_turnover=r / equity,
        expenses_to_equity_yoy=yoy(expenses / equity),
        roa_y=annual(roa),
        opt_tpro=op / flow("TOTAL_PROFIT"),
        ncf_to_market=cf + roll(flow("NETCASH_INVEST")) + roll(flow("NETCASH_FINANCE")),
        fcf_to_market=cf - roll(flow("CONSTRUCT_LONG_ASSET")),
        ebitda_to_market=annual(field("EBITDA")),
        earnings_cut_to_market=annual(field("DEDUCTED_PROFIT")),
        ocf_to_market=cf,
        etp5=roll(profit, 20) / 5,
        pegh5=ttm
        * ((ttm / lag(ttm, 20)).where((ttm > 0) & (lag(ttm, 20) > 0)) ** 0.2 - 1)
        * 100,
    )
    result = clean(pd.DataFrame(out))
    # Later restatements must not propagate into earlier training periods.
    result["visible"] = pd.to_datetime(f.pub).groupby(level=0).cummax()
    result["quality_composite"] = roe
    return result.reset_index()


def panel(name, records, close, mv=None):
    f = (
        records.dropna(subset=["visible"])
        .sort_values(["visible", "period"])
        .drop_duplicates(["visible", "symbol"], keep="last")
    )

    # Carry the row identifier per issuer (including explicit missing fields).
    f = f[f.symbol.isin(close.columns)].reset_index(drop=True)
    if f.empty:
        return close * np.nan
    f["row_id"] = np.arange(len(f))
    grid = (
        f.pivot(index="visible", columns="symbol", values="row_id")
        .reindex(columns=close.columns)
        .ffill()
    )
    grid.index = grid.index + pd.Timedelta(days=1)
    idx = grid.reindex(close.index, method="ffill").fillna(-1).to_numpy(dtype=int)
    dates = f.visible.to_numpy(dtype="datetime64[ns]")[idx]
    age = close.index.to_numpy(dtype="datetime64[ns]")[:, None] - dates
    valid = (
        (idx >= 0) & (age <= np.timedelta64(200, "D")) & (age > np.timedelta64(0, "D"))
    )

    def align(key):
        return pd.DataFrame(
            np.where(valid, f[key].to_numpy()[idx], np.nan),
            index=close.index,
            columns=close.columns,
        )

    if name == "quality_composite":
        return (
            rank(align("roe_ttm"))
            + rank(align("cash_profit_ratio"))
            - rank(align("debt_asset_ratio"))
        ) / 3
    x = align(name)
    if name == "roe_ttm_lag63d":
        return x.shift(63)
    if name in ("peg_252d", "pegh5"):
        return close / x
    if name == "eap":
        return rank(x / close)
    if name.endswith("_to_market") or name in ("market_value_leverage", "etp5"):
        if mv is None:
            raise ValueError("缺少总市值")
        return x / mv
    return (
        rank(x)
        if name in ("sa", "pa", "eaa", "opt_tpro", "npm_tsh") or name.endswith("_yoy")
        else x
    )
