"""Read-only cross-check of index membership. Write issue lists outside the snapshot."""

from pathlib import Path
import hashlib
import json
import os

import duckdb
import pandas as pd

base = Path(__file__).resolve().parents[1]
root = Path(os.getenv("AFQ_DATA_DIR", base / "afq-data")).resolve()


def check(path, expected):
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise ValueError(f"校验失败 {path.name}")


def audit():
    meta = json.loads((root / "history/latest.json").read_bytes())
    key = meta["snapshot"]
    folder = root / "history" / key
    output = root / "audits" / key
    output.mkdir(parents=True, exist_ok=True)
    archive = root / "raw/history" / meta.get("raw_cache", meta["requested_end"])
    for name, sha in meta["checksums"].items():
        check(folder / name, sha)
    for name, info in meta["sources"].items():
        check(archive / name, info["sha256"])
    with duckdb.connect(config={"threads": 2, "memory_limit": "1300MB"}) as db:
        db.from_parquet(str(folder / "members.parquet")).create_view("members")
        db.from_parquet(str(archive / "membership_intervals.parquet")).create_view(
            "intervals"
        )
        db.read_csv(str(folder / "coverage-by-date.csv")).create_view("coverage")
        gaps = db.execute("""WITH keys AS (
            SELECT date,ticker FROM coverage JOIN intervals
            ON date>=start AND (date<"end" OR "end" IS NULL)
            WHERE records<expected)
            SELECT k.* FROM keys k ANTI JOIN members USING(date,ticker)
            ORDER BY date,ticker""").df()
        skipped = db.execute("""SELECT date,ticker,source,halt_reason
              FROM members WHERE NOT actual_price ORDER BY date,ticker""").df()
        stats = db.execute("""SELECT YEAR(date) AS year,count(*) AS rows,
            count(distinct ticker) AS tickers,count(distinct date) AS days,
            sum(actual_price)::INTEGER AS prices,
            sum(actual_price AND valid_bar)::INTEGER AS full_bars
            FROM members GROUP BY year ORDER BY year""").df()
        m = meta["members"]
        if (
            len(gaps) != m["missing"]
            or len(skipped) != m["excluded"]
            or stats.rows.sum() != m["rows"]
            or stats.prices.sum() != m["observed"]
            or stats.full_bars.sum() != m["full_ohlcv"]
        ):
            raise ValueError("独立汇总与归档不一致")
        gaps.to_csv(output / "missing.csv", index=False)
        skipped.to_csv(output / "excluded.csv", index=False)
        stats.to_csv(output / "years.csv", index=False)
    daily = pd.read_csv(folder / "SPX.csv")
    if len(daily) != meta["expected_sessions"] or daily.date.duplicated().any():
        raise ValueError("指数交易日不匹配")
    dates = gaps.date.dt.strftime("%Y-%m-%d")
    recent = int((dates > m["end"]).sum())
    idx = meta["index"]
    lines = [
        "# 近 50 年美股数据核验",
        "",
        f"快照 {key}，请求区间 {meta['requested_start']} 至 {meta['requested_end']}，按纽约交易日核验。",
        "",
        "## 指数",
        "",
        f"标普 500 价格指数覆盖 {idx['start']} 至 {idx['end']}，共 {idx['rows']:,} 个交易日。"
        "仅用于研究市场环境，不作为可交易标的。",
        f"主源为 Cboe。剔除日历外日期 {', '.join(idx['non_sessions']) or '无'}。"
        f"由第二来源 ^GSPC 补充的日期为 {', '.join(idx['secondary']) or '无'}。",
        f"交叉核验 {idx['checked']:,} 日，差异超过 0.05 点的记录有 {idx['differences_gt_005']} 条，保留主源并列入复核。",
        "",
        "## 历史成分股",
        "",
        f"成员生效日含当日，退出日不含当日。共 {m['tickers']:,} 个代码、{m['days']:,} 个交易日，最后一日为 {m['end']}。",
        f"预期 {m['rows'] + m['missing']:,} 条，收到 {m['rows']:,} 条。缺 {m['missing']:,} 条，"
        f"其中来源末日之后缺 {recent} 条，此前缺 {m['missing'] - recent} 条。",
        f"隔离停牌或沿用前收的 {len(skipped):,} 条，余下 {m['observed']:,} 条有效价格。"
        f"其中 {m['full_ohlcv']:,} 条同时具备合法开高低收和正成交量。",
        "不同来源的拆股口径和修订历史有差异。早期大量数据只有收盘价，禁止用收盘价伪造开盘成交。",
        "",
        "## 复核文件",
        "",
        "- [缺失日期和证券](missing.csv)",
        "- [禁止参与模拟的停牌及沿用前收记录](excluded.csv)",
        "- [各年覆盖统计](years.csv)",
        f"- [原始来源及校验和](../../history/{key}/manifest.json)",
        f"- [指数差异明细](../../history/{key}/index-review.csv)",
        f"- [逐日完整率](../../history/{key}/coverage-by-date.csv)",
        f"- [各代码实际日期](../../history/{key}/coverage-by-ticker.csv)",
        "",
        "本次核对覆盖原始文件摘要、输出文件摘要、历史成员键、停牌标记与分年合计。没有用插值填补交易日。",
        "原始数据仅保存在本机研究目录中。使用前请依据对应来源的授权核实适用用途。",
    ]
    (output / "coverage.md").write_text("\n".join(lines) + "\n", encoding="utf8")
    print(output, len(gaps), len(skipped), len(stats))


if __name__ == "__main__":
    audit()
