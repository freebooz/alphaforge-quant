# AlphaForge Quant 盈利能力复算记录

2026-12-25 · [架构与功能规划 V1.1](multi-market-plan-v1.1.md) · [审查结论](profitability-review.md)

## 复算范围

原实验 `46fbc331f71a43e28ec19f2b7e808063`，快照 `b2f29d10c0101413344a`，旧协议 `AFM-1.1-price-v2`。本次检查了本地数据库登记的归档摘要、文件集合、预测、行情和账本。使用原回放器和已保存的预测重算，主策略逐日净值、决策、事件及配对区间均与原文件一致。未重新拟合模型，未使用第二套独立撮合引擎。这项复算核对了可重复性，不能排除原引擎和新复算共有的假设错误。

原始本金 100,000 美元，4 股中每月选 3 股，股票目标合计 95%，单票上限 40%，按前一决策时点已知价格定量，下一交易日开盘模拟执行。日成交上限参考此前 20 日均量的 0.1%。基准为同期同池 4 股等权。下列均为累计结果，未计全部运营成本、适用税费及期末清仓。负号表示模型落后。

## 结果与解释

**分折重建。** 样本外净值连续传递，后两折从前一折末日估值开始。折内百分比应分别复利连乘，不能直接相加。前两折领先的是等权组合。

- 2023-06-21 至 2024-06-20，模型 21.2366%，等权 26.1137%，相差 −4.8771 个百分点。
- 2024-06-21 至 2025-06-24，模型 10.1901%，等权 11.7184%，相差 −1.5283 个百分点。
- 2025-06-25 至 2026-06-25，模型 21.3441%，等权 12.5904%，相差 +8.7537 个百分点。
- 合并后模型 62.10446%，等权 58.63108%，相差 +3.47338 个百分点。配对循环分块按 20 日取块、1,000 次重抽、种子 42，累计差额的 95% 区间为 −30.95 至 +36.06 个百分点。区间没有按整个研究族的搜索次数校正。

**预测质量。** 预测从次日开盘至第 20 个交易日收盘。只用样本外期内到期的 2,944 条预测。阈值 0.5 下全部看涨。模型 Brier 分数 0.24242，过去 252 个已成熟决策日的滚动上涨比例基线为 0.24463，越小越好。基线严格排除当日才到期的标签。差异很小，没有进行显著性认定。月末 36 次决策中 35 次有本期内成熟标签，其中 1 次融合排名全部相同，余下 34 次的平均秩相关为 0.09766。全日有效截面平均值为 0.01140。两者抽样频率不同，均不能直接换算成交易收益。

**三种选股对照。** 只替换分数序列，同一行情、可用股票、开盘、成本、调仓时钟、风控及记账逻辑保持不变。

1. 固定排除一只，余下三只每月恢复等权。依次排除 AAPL、AIG、BAC、WM 的收益为 60.75%、64.78%、42.43%、65.33%。其中两组更高。不能事后选择其中一组替代主策略。
2. 原策略在 36 个月末发生 21 次被排除证券切换。保持切换日期不变，将整条排除序列中的股票名作全部 24 种一一映射。含原策略在内有 7 种达到或超过原收益，中位数 51.99%。约束的是成员切换日期，实际换手金额与成交不能完全匹配。
3. 固定种子 42，每个调仓日独立生成 4 个连续均匀随机数，排序选前三。512 条路径中 116 条达到或超过原收益，占 22.66%，中位数 51.53%，第 5 至 95 百分位为 29.36% 至 76.43%。随机策略保留相同持股数，但换手与行业暴露可能不同。

这些对照全部使用同一段行情，属于审查后补做的诊断。路径比例既不能当成盈利概率，也不能当成预登记显著性检验的 p 值。

**成本对照。** 为复现旧协议，将每笔 1 美元费用及单边 5 个基点不利成交偏移同时乘以下列倍数。各场景从相同本金重新撮合，不复用旧持仓。

- 零成本时模型 64.3784%，等权 58.9868%，差 +5.3916 个百分点，模型成交 117 笔，拒绝 6 笔。
- 一倍时模型 62.1045%，等权 58.6311%，差 +3.4734 个百分点，模型成交 119 笔，拒绝 5 笔。
- 两倍时模型 54.2745%，等权 58.2857%，差 −4.0112 个百分点，模型成交 114 笔，拒绝 10 笔。
- 三倍时模型 58.18115%，等权 57.89805%，差 +0.2831 个百分点，模型成交 113 笔，拒绝 11 笔。

交易成本改变账户权益、开盘可用额度及后续权重。三倍成本时收益高于两倍，两个情景的成交和拒单也已不同，不能据此推导更高费用有益。对同一批订单做成本归因时要与重新撮合分列。

## 可复现的只读计算

以下代码已在项目现有 Python 环境运行。工作目录为项目根目录，使用本地 SQLite、原封存文件和已有 Rust 计算库。以 Python 标准模式运行，保留断言。若基础协议、证券轴、摘要或逐笔结果改变，应先核实差异再做对照。所有模拟均在内存中进行。

```python
from collections import Counter
from itertools import permutations
from pathlib import Path
import json
import sqlite3
import numpy as np
import pandas as pd
from scipy.stats import spearmanr
from afq.data import features, reopen
from afq.evidence import verify
from afq.policy import COST_BP, FEE, TOP_K
from afq.research import bootstrap, replay

root = Path("afq-data")
run = "46fbc331f71a43e28ec19f2b7e808063"
folder = root / "runs" / run
db = sqlite3.connect((root / "jobs.db").resolve().as_uri() + "?mode=ro", uri=True)
try:
    seal, = db.execute("SELECT sha256 FROM run_seals WHERE run_id=?", (run,)).fetchone()
finally:
    db.close()
assert seal == "552104d1c240d868670b10f7be46238353d88c574260f9733d6469cf200f2700"
r = verify(root, run, seal)
assert (COST_BP, FEE, TOP_K) == (5, 100, 3)
assert r["snapshot"]["snapshot"] == "b2f29d10c0101413344a"
raw, _ = reopen(root, r["snapshot"]["snapshot"])
panel, _, _, y = features(raw)
axis = panel["close"].columns[:-1].tolist()
assert axis == ["AAPL", "AIG", "BAC", "WM"]
start, end = len(y) - 882, len(y) - 127
dates = panel["close"].index[start:end+1].strftime("%Y-%m-%d").tolist()
assert len(dates) == 756 and dates == r["backtest"]["dates"]
assert panel["member"].iloc[start:end+1, :-1].to_numpy().all()
p = pd.read_parquet(folder / "predictions.parquet")
o = pd.read_parquet(folder / "outcomes.parquet")
hist = p[p.environment.eq("historical")]
bt = json.loads((folder / "backtest-ensemble.json").read_text("utf8"))
scores = np.zeros(y.shape)
scores[start:end+1] = hist.pivot(
    index="decision", columns="symbol", values="ensemble"
).loc[dates, axis].values

def play(s, strategy="ensemble", m=1):
    return replay(panel, {"ensemble": s}, start, end, strategy,
                  cost_bp=COST_BP*m, fee=FEE*m)

def net(z):
    return z["metrics"]["net_return"]

ref = play(scores)
assert all(ref[k] == bt[k] for k in ("decisions", "events", "nav"))
eq = play(scores, "equal")
assert bootstrap(ref["nav"], eq["nav"]) == r["interval"]
print("paired", r["interval"])
for i in [0, 252, 504]:
    a, b = max(0, i-1), i+251
    print(dates[i], dates[b], [z["nav"][b] / z["nav"][a] - 1 for z in (ref, eq)])

days = [d["date"] for d in ref["decisions"]]
idx = np.array([dates.index(d) + start for d in days])
out = np.array([next(j for j, k in enumerate(axis) if not d["weights"][k])
                for d in ref["decisions"]])
print("decisions, switches, omitted", len(idx), (np.diff(out) != 0).sum(), Counter(out))
assert len(idx) == 36
rows = hist.merge(o, on="id", validate="1:1")
rows = rows[rows.exit <= dates[-1]].copy()
assert len(rows) == 2944 and (rows.probability > .5).all()
ic = [spearmanr(g.ensemble, g.observed_return).statistic
      for d, g in rows.groupby("decision") if g.ensemble.nunique() > 1 and d in days]
print("month-end n, valid, IC", rows[rows.decision.isin(days)].decision.nunique(),
      len(ic), np.mean(ic))
q = {}
for i, d in enumerate(dates, start):
    window = y[i-20-252:i-20]
    assert np.isfinite(window).all()
    q[d] = (window > 0).mean()
truth = (rows.observed_return > 0).astype(float)
print("Brier model, trailing prevalence", ((rows.probability-truth)**2).mean(),
      ((rows.decision.map(q)-truth)**2).mean())

def omit(missing):
    x = np.ones(y.shape)
    x[idx, missing] = 0
    return play(x)

assert omit(out)["events"] == bt["events"]
print("static", {k:net(omit(j)) for j,k in enumerate(axis)})
perm = [net(omit(np.array(z)[out])) for z in permutations(range(4))]
print("permutation", len(perm), (np.array(perm) >= net(ref)).sum(), np.median(perm))
rng = np.random.default_rng(42)
fake = np.zeros(y.shape)
vals = []
for _ in range(512):
    fake[idx] = rng.random((len(idx), len(axis)))
    vals.append(net(play(fake)))
print("random", len(vals), (np.array(vals) >= net(ref)).sum(),
      np.quantile(vals, [.05, .5, .95]))
for m in [0, 1, 2, 3]:
    aa, bb = play(scores, m=m), play(scores, "equal", m)
    print("cost", m, net(aa), net(bb), net(aa)-net(bb),
          [(z["metrics"]["trades"], z["metrics"]["rejects"]) for z in (aa, bb)])
    if m >= 2:
        assert np.isclose(net(aa), r["stress"][str(m)]["net_return"])
```
