"""Mainland exchange sessions, including SSE notice 2026-4229.
https://www.sse.com.cn/disclosure/announcement/general/c/c_20261223_10841920.shtml
"""

from functools import lru_cache
import pandas as pd
import exchange_calendars as xc
from exchange_calendars.exchange_calendar_xshg import XSHGExchangeCalendar


class MainlandCalendar(XSHGExchangeCalendar):
    @classmethod
    def precomputed_holidays(cls):
        known = super().precomputed_holidays()
        if known.max().year >= 2027:
            return known
        for first, last in [
            ("01-01", "01-03"),
            ("02-05", "02-13"),
            ("04-03", "04-05"),
            ("05-01", "05-05"),
            ("06-09", "06-09"),
            ("09-15", "09-15"),
            ("10-01", "10-07"),
        ]:
            known = known.union(pd.bdate_range("2027-" + first, "2027-" + last))
        return known


@lru_cache(maxsize=12)
def get_calendar(exchange, start=None):
    if exchange in ("XSHG", "XSHE", "XBSE"):
        return MainlandCalendar(start=start, end=MainlandCalendar.bound_max())
    return xc.get_calendar(exchange, start=start)
