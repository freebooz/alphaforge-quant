"""Export a run report from the same verified evidence as the dashboard."""

from .data import atomic


def write_report(out, r):
    stats = r["diagnostics"]
    band = r["interval"]
    source = r["snapshot"]

    def percent(x):
        return "无法计算" if x is None else f"{x:.2%}"

    lines = [
        "# AlphaForge Quant 研究报告",
        "",
        f"编号 {r['run_id']} · 结束于 {r['finished']} · 历史研究及本地模拟",
        "",
        "## 准入结论",
        "",
        f"**{r['gate']['reason']}。** 未晋升，未发出真实订单。真实前瞻共 {r['forward_days']} 个交易日。",
        "",
        f"主对照为等权组合，融合策略的累计净收益差为 {band['excess']:.2%}。"
        f"按 {band['block']} 日配对分块重抽 {band['reps']} 次，95% 区间为 "
        f"{band['low']:.2%} 至 {band['high']:.2%}。该区间描述历史样本的不确定性。",
        "",
        "## 数据与方法",
        "",
        f"{source['source']}，{source['start']} 至 {source['end']}，共 {source['rows']} 行。"
        f"标的为 {', '.join(source['symbols'])}。快照为 {source['snapshot']}。",
        "",
        f"每段账户初始 {r['protocol']['capital_usd']:,.0f} 美元。每月调仓，每笔佣金 {r['protocol']['fee_usd']:.2f} 美元，买卖双向各偏移 {r['protocol']['adverse_bps']} 个基点并向不利方向取整至美分。"
        f"执行核心为 {r['protocol']['core']}。每个交易日核对持仓、现金及净值。",
    ]
    for title, section in (
        ("滚动样本外回测", r["backtest"]),
        ("独立记账的历史模拟回放", r["paper"]),
    ):
        lines.extend(
            [
                "",
                f"## {title}",
                "",
                "从 " + section["dates"][0] + " 至 " + section["dates"][-1] + "。",
                "",
                "|策略|交易成本后收益|最大回撤幅度|期末净值（USD）|成交|佣金与滑点（USD）|冻结|",
                "|---|---:|---:|---:|---:|---:|---|",
            ]
        )
        for name, rec in section["strategies"].items():
            m = rec["metrics"]
            lines.append(
                f"|{name}|{m['net_return']:.2%}|{m['max_drawdown']:.2%}|"
                f"{m['final_usd']:,.2f}|{m['trades']}|{m['fee_usd'] + m['impact_usd']:.2f}|"
                f"{'是' if rec['frozen'] else '否'}|"
            )
        for key in ("equal", "spy"):
            if not section["strategies"][key]["metrics"]["trades"]:
                lines.extend(
                    [
                        "",
                        f"**对照不可用** · {key.upper()} 未成交，表中仅为账户现金收益，不能代表标的持有收益。",
                    ]
                )
    if "validation" in r:
        v = r["validation"]
        eligible = r["coverage"]
        lines.extend(
            [
                "",
                "## 时点资格与研究记录",
                "",
                f"当日成分样本 {eligible['eligible_cells']} / {eligible['total_cells']}，成熟样本外 {eligible['mature_oos']}。月末成熟决策 {v['mature_decisions']} 次。",
                f"本次目标 {r['protocol']['target_exposure']:.0%}，硬上限 {r['protocol']['gross_budget']:.0%}。历史回放不具备独立终检资格。",
                f"研究族校正下界 {v['adjusted_interval']['low']:.2%}。各策略收益表只扣交易成本。",
                "",
                "## 同成本压力对照",
                "",
            ]
        )
        for multiplier, g in v["costs"].items():
            rows = g["strategies"]
            a, b = [rows[k]["metrics"] for k in ("ensemble", "equal")]
            lines.append(
                f"- {multiplier} 倍。融合 {a['net_return']:.2%}，等权 {b['net_return']:.2%}，差额 {percent(g['excess'])}，融合拒单 {a['rejects']} 笔。"
            )
        for key, title in [
            ("one_session_late", "延迟一交易日"),
            ("capacity_half", "容量减半"),
            ("open_gap_100bp", "开盘价上移 1%"),
        ]:
            scenario = v.get("execution", {}).get(key)
            if scenario:
                lines.append(
                    f"- {title}，相对等权 {percent(scenario['excess'])}，{'通过' if scenario['passed'] else '未通过'}。"
                )
        if v["operational_costs_included"]:
            lines.append(
                f"- 另扣年度增量运营费用 {v['annual_cost_usd']} 美元，按 252 日折算。主策略收益 {percent(v['after_operations_return'])}，相对等权 {percent(v['after_operations_excess'])}。"
            )
        else:
            lines.append("- 未登记年度运营成本，不能推断全成本盈利。")
        lines.extend(["", *[f"- 阻断原因 · {msg}" for msg in v["blockers"]]])
        lines.extend(
            [
                "",
                f"增量相对全量历史模拟差额 {v['evolution']['difference']:.2%}。未自动晋升。",
            ]
        )
    if "competition" in r:
        c = r["competition"]
        lines.extend(
            [
                "",
                "## 同期预测能力与逐折否决",
                "",
                "|算法|上涨预测|准确率|平衡准确率|ROC-AUC|PR-AUC|MCC|Rank IC|退化|",
                "|---|---:|---:|---:|---:|---:|---:|---:|---|",
            ]
        )
        for key, rec in c["models"].items():
            nums = [
                percent(rec[k])
                for k in (
                    "predicted_up_share",
                    "accuracy",
                    "balanced_accuracy",
                    "auc",
                    "pr_auc",
                )
            ]
            ic = "无有效截面" if rec["rank_ic"] is None else f"{rec['rank_ic']:.4f}"
            lines.append(
                f"|{key}|{'|'.join(nums)}|{rec['mcc']:.4f}|{ic}|{'、'.join(rec['reasons']) or '未触发'}|"
            )
        lines.extend(
            [
                "",
                *[f"- {reason}" for reason in c["blockers"]],
                "",
                "以上为已见历史区间的探索结果，未获得独立前瞻证据。资金容量、价差、冲击和运营费用均为情景假设。",
            ]
        )
    lines.extend(
        [
            "",
            "## 压力测试与预测误差",
            "",
            f"双倍成本时融合组合净收益为 {r['stress']['2']['net_return']:.2%}，"
            f"三倍时为 {r['stress']['3']['net_return']:.2%}。",
            "",
            f"样本外区间内成熟的 {stats['count']} 条预测，方向准确率 {stats['hit_rate']:.2%}，"
            f"Brier 分数 {stats['brier']:.4f}，收益 MAE {stats['mae']:.2%}，"
            f"实际低于预测下侧 10% 分位数的比例为 {stats['below_q10']:.2%}。",
            "",
            f"多数类基线 {stats['majority_accuracy']:.2%}，预测上涨占比 {stats['predicted_up_share']:.2%}，"
            f"平衡准确率 {percent(stats['balanced_accuracy'])}，AUC {percent(stats['auc'])}，MCC {stats['mcc']:.4f}。",
            f"主模型待到期 {r['pending']} 条。增量模型已到期 {r['incremental_actuals']} 条，待到期 {r['incremental_pending']} 条。",
            "",
            "## 解释边界",
            "",
            *["- " + s for s in r["limits"]],
            "",
            "[实验协议](protocol.json) · [模型切分与漂移](models.json) · [模拟账本](paper-ensemble.json) · [详细指标](report.json)",
        ]
    )
    atomic(out / "report.md", ("\n".join(lines) + "\n").encode("utf-8"))
