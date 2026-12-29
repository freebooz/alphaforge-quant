"""Public reference, market and economic inputs. Never infer a vintage from period end."""

from datetime import datetime
from email.utils import parsedate_to_datetime
import io
import os
import zipfile
import xml.etree.ElementTree as ET
import pandas as pd
import numpy as np
from .collector_io import receipt
from .data import load, digest
from .history import checksum
from . import center_official, center_rights

NASDAQ = "https://www.nasdaqtrader.com/"
CBOE = "https://cdn-api.cboe.com/api/global/us_indices/daily_prices/"
SEC = "https://www.sec.gov/files/dera/data/financial-statement-data-sets/"
FRED = {
    "DFF": "percent",
    "GDP": "billions_USD_SAAR",
    "CPIAUCSL": "1982-84=100",
    "PCE": "billions_USD_SAAR",
    "PCEPI": "2017=100",
    "UNRATE": "percent",
    "PAYEMS": "thousand",
    "M2SL": "billions_USD",
    "DTWEXBGS": "2006=100",
    "DGS10": "percent",
    "INDPRO": "2017=100",
    "T10Y2Y": "percentage_points",
}
URL = {
    **{"bls/" + s: center_official.url("bls/" + s) for s in center_official.BLS},
    "bea/gdp": "https://apps.bea.gov/api/data/",
    "directory": NASDAQ + "dynamic/SymDir/nasdaqtraded.txt",
    "halts": NASDAQ + "rss.aspx?feed=tradehalts",
    "fed": "https://www.federalreserve.gov/feeds/press_all.xml",
    "treasury": "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv",
    **{k: CBOE + k + "_History.csv" for k in ("VIX", "SPX")},
    **{k: "https://fred.stlouisfed.org/graph/fredgraph.csv?id=" + k for k in FRED},
}


def endpoint(key):
    if key.startswith("treasury/"):
        year = key.split("/")[1]
        if (
            not year.isdecimal()
            or len(year) != 4
            or not 1990 <= int(year) <= datetime.now().year
        ):
            raise ValueError("期限利率年份无效")
        return URL["treasury"].format(year=year)
    if key.startswith("volume/"):
        return center_official.url(key)
    if key.startswith("sec/"):
        return SEC + key.split("/")[1] + ".zip"
    return URL[key].format(year=datetime.now().year)


def provider(key):
    if key in FRED:
        return "fred"
    if key.startswith(("sec/", "bea/", "bls/", "treasury/")):
        return key.split("/")[0]
    if key.startswith("volume/") or key in ("SPX", "VIX"):
        return "cboe"
    return {"directory": "nasdaq", "halts": "nasdaq"}.get(key, key)


def fetch(root, key):
    if not center_rights.rights(provider(key))["collect"]:
        from .collector_io import Wait

        raise Wait(403, 86400)
    if key == "bea/gdp":
        if not os.getenv("BEA_API_KEY"):
            from .collector_io import Wait

            raise Wait(403, 86400)
        return receipt(
            root,
            key,
            endpoint(key),
            params=dict(
                UserID=os.environ["BEA_API_KEY"],
                method="GetData",
                DatasetName="NIPA",
                TableName="T10101",
                Frequency="Q",
                Year="ALL",
                ResultFormat="JSON",
            ),
        )
    if key.startswith("sec/"):
        info = root / "receipts" / (digest(key.encode()) + ".json")
        if info.exists():
            rec = load(info)
            path = info.parent / rec["sha"]
            if (
                path.is_file()
                and checksum(path) == rec["sha"]
                and pd.Timestamp.now(tz="UTC") - pd.Timestamp(rec["received"])
                < pd.Timedelta(days=30)
            ):
                return path, dict(rec, downloaded=0)
    return receipt(root, key, endpoint(key), large=key.startswith("sec/"))


def directory(path):
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    lines = [x for x in lines if x.strip()]
    if not lines[-1].startswith("File Creation Time: "):
        raise ValueError("目录被截断")
    created = pd.Timestamp(
        datetime.strptime(
            lines[-1].split("|")[0].split(": ", 1)[1].strip(), "%m%d%Y%H:%M"
        ),
        tz="America/New_York",
    ).tz_convert("UTC")
    frame = pd.read_csv(
        io.StringIO("\n".join(lines[:-1])), sep="|", dtype=str, keep_default_na=False
    )
    frame = frame.loc[frame["Test Issue"] == "N"].copy()
    result = frame[
        [
            "Symbol",
            "Security Name",
            "Listing Exchange",
            "ETF",
            "Financial Status",
            "CQS Symbol",
            "NASDAQ Symbol",
            "Nasdaq Traded",
        ]
    ].copy()
    result.columns = [
        "symbol",
        "name",
        "exchange",
        "etf",
        "status",
        "cqs",
        "nasdaq",
        "traded",
    ]
    if result.symbol.duplicated().any() or result.symbol.eq("").any():
        raise ValueError("证券代码冲突")
    result["kind"] = np.where(result.etf == "Y", "ETF", "listed")
    result["at"] = created
    return result


def news(path, key):
    payload = path.read_bytes()
    if b"<!DOCTYPE" in payload.upper():
        raise ValueError("XML")
    stream = ET.fromstring(payload)
    rows = []
    for item in stream.findall("./channel/item"):
        fields = {x.tag.split("}")[-1]: (x.text or "").strip() for x in item}
        row = dict(
            title=fields["title"],
            at=pd.Timestamp(parsedate_to_datetime(fields["pubDate"])).tz_convert("UTC"),
            link=fields.get("link", ""),
        )
        if key == "halts":
            row.update(
                symbol=fields["IssueSymbol"],
                reason=fields.get("ReasonCode"),
                halt_date=fields.get("HaltDate"),
                halt_time=fields.get("HaltTime"),
                resume_date=fields.get("ResumptionDate"),
                resume_trade=fields.get("ResumptionTradeTime"),
                resume_quote=fields.get("ResumptionQuoteTime"),
                zone="America/New_York",
            )
        rows.append(row)
    return pd.DataFrame(rows).drop_duplicates()


def series(path, key):
    if key.startswith(("bls/", "bea/")):
        return center_official.macro(path, key)
    if key.startswith("volume/"):
        return center_official.volume(path, key)
    if key == "directory":
        return directory(path)
    if key in ("halts", "fed"):
        return news(path, key)
    x = pd.read_csv(path)
    if key in FRED:
        if list(x.columns) != ["observation_date", key]:
            raise ValueError("序列错误")
        x.columns = ["date", "value"]
        x["value"] = pd.to_numeric(x.value.replace(".", np.nan))
        x = x.dropna().copy()
        x["unit"] = FRED[key]
    elif key == "treasury" or key.startswith("treasury/"):
        if "10 Yr" not in x or "Date" not in x:
            raise ValueError("期限利率字段不符")
        x = (
            x.melt("Date", var_name="maturity", value_name="value")
            .dropna()
            .rename(columns={"Date": "date"})
        )
        x["unit"] = "percent"
    else:
        x.columns = x.columns.str.lower()
        x = x.rename(columns={key.lower(): "close"})
        if "close" not in x or (x.close <= 0).any():
            raise ValueError("指数收盘异常")
        if "high" in x:
            x["invalid"] = (
                (x.high < x[["open", "low", "close"]].max(axis=1))
                | (x.low > x[["open", "close"]].min(axis=1))
                | (x.low <= 0)
            )
        x["unit"] = "index_points"
    x["date"] = pd.to_datetime(x.date, format="mixed").dt.date
    if key.startswith("treasury/") and any(day.year != int(key[-4:]) for day in x.date):
        raise ValueError("期限利率年份不符")
    keys = ["date", "maturity"] if provider(key) == "treasury" else ["date"]
    if (
        x.duplicated(keys).any()
        or not np.isfinite(x.select_dtypes("number")).all().all()
    ):
        raise ValueError("序列冲突或缺值")
    x["symbol"] = key
    return x


TAGS = {
    "Revenues",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "SalesRevenueNet",
    "NetIncomeLoss",
    "Assets",
    "Liabilities",
    "StockholdersEquity",
    "GrossProfit",
    "NetCashProvidedByUsedInOperatingActivities",
    "EntityCommonStockSharesOutstanding",
    "CommonStockSharesOutstanding",
    "EntityPublicFloat",
    "CashAndCashEquivalentsAtCarryingValue",
    "OperatingIncomeLoss",
    "CostOfRevenue",
    "PaymentsToAcquirePropertyPlantAndEquipment",
}


def filings(path):
    with zipfile.ZipFile(path) as z:
        if sum(x.file_size for x in z.infolist()) > 3 * 1024**3:
            raise ValueError("财务包超限")
        fields = ["adsh", "cik", "name", "sic", "form", "filed", "accepted", "period"]
        with z.open("sub.txt") as f:
            sub = pd.read_csv(
                f, sep="\t", usecols=fields, dtype=str, encoding="utf-8", quoting=3
            )
        sub["at"] = (
            pd.to_datetime(sub.accepted, format="mixed")
            .dt.tz_localize("America/New_York", ambiguous="raise", nonexistent="raise")
            .dt.tz_convert("UTC")
        )
        with z.open("num.txt") as f:
            for df in pd.read_csv(
                f,
                sep="\t",
                dtype=str,
                quoting=3,
                chunksize=60000,
                usecols=lambda x: x
                in (
                    "adsh",
                    "tag",
                    "version",
                    "ddate",
                    "qtrs",
                    "uom",
                    "value",
                    "coreg",
                    "segments",
                ),
            ):
                ok = df.tag.isin(TAGS) & df.value.notna()
                for key in ("coreg", "segments"):
                    if key in df:
                        ok &= df[key].isna()
                if not ok.any():
                    continue
                fact = (
                    df.loc[ok]
                    .drop(columns=["coreg", "segments"], errors="ignore")
                    .merge(sub, on="adsh", validate="many_to_one")
                )
                if not np.isfinite(pd.to_numeric(fact.value)).all():
                    raise ValueError("财报数值异常")
                yield fact
