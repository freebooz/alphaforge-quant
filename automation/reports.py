"""Chinese operational summaries, versioned together with their underlying evidence."""

from afq.jobs import sql
from .contracts import A, B
from .workflow import evidence, lock
from .review import review_notes


def show(value):
    return "待核验" if value is None else str(value)


def report(db, result, period="iteration"):
    state = lock(db)
    now = result["evaluation_time"]
    engineering = result["engineering"]
    investment = result["investment_capability"]
    operation = result["autonomous_operation"]
    costs = result["cost"]
    summary = []
    for role in (A, B):
        run = sql(
            db,
            """SELECT r.id,r.status,r.diagnostic,t.kind,t.status AS phase
                FROM automation_runs r JOIN automation_tasks t ON r.task_id=t.id
                WHERE r.agent_id=? ORDER BY r.started_at DESC LIMIT 1""",
            (role,),
        ).fetchone()
        summary.append(
            f"{role} {run['kind']} {run['phase']} · {run['id']}"
            if run
            else f"{role} 尚无执行记录"
        )
    daily = sql(
        db,
        """SELECT COUNT(*) AS n, CASE WHEN count(output_tokens)=count(*)
              AND count(input_tokens)=count(*) THEN sum(input_tokens+output_tokens) END AS tokens
              FROM automation_usage WHERE day=?""",
        (now[:10],),
    ).fetchone()
    changes = sql(
        db,
        """SELECT objective,status,reason FROM automation_tasks
                WHERE iteration_id=? ORDER BY created_at""",
        (result["iteration_id"],),
    ).fetchall()
    findings = [
        row["objective"] + " · " + row["status"] + " " + row["reason"]
        for row in changes
    ]
    shadow = result["observations"].get("ledger_shadow")
    if shadow:
        findings.append(
            f"账务影子核对 {shadow['status']} · {shadow['accounts']} 个账户 · "
            f"{shadow['events']} 条事件 · {shadow['fills']} 笔成交 · "
            f"证据 {show(shadow['evidence'])} · 不计入前瞻业绩，保留独立审批"
        )
    lines = [
        "# AlphaForge Quant 自主迭代运行报告",
        "## 一、当前运行状态",
        f"{now} · {result['evaluated_version']} · {show(result['iteration_id'])} · {result['current_level']}",
        *summary,
        "调度"
        + ("已暂停" if state["paused"] else "运行中")
        + " · 模拟运行 "
        + operation["status"],
        "## 二、本轮处理的问题",
        *(findings or ["没有新任务，继续观察"]),
        "## 三、独立评估结果",
        *review_notes(db, result),
        f"工程得分 {engineering['score']}/100 · 证据覆盖 {engineering['evidence_coverage']:.0%}",
        *[a["name"] + " · " + a["status"] for a in engineering["items"]],
        "否决项 " + ("、".join(result["veto_issues"]) or "本次未检出"),
        "## 四、投资能力验证",
        f"前瞻 {investment['forward_trading_days']} 个交易日 · 完成预测 {investment['completed_predictions']} · 成交 {show(investment['completed_trades'])}",
        f"净收益 {show(investment['net_return'])} · 基准收益 {show(investment['benchmark_return'])} · 最大回撤 {show(investment['maximum_drawdown'])} · {investment['statistical_evidence']}",
        "## 五、资源及费用",
        f"当日预留执行次数 {daily['n']} · Token {show(daily['tokens'])} · A 费用 {show(costs['agent_a_cost'])} · B 费用 {show(costs['agent_b_cost'])}",
        f"付费预留 {show(costs['reserved_cost'])} USD · 余额 {show(costs['remaining_budget'])} USD",
        "## 六、下一步自动执行内容",
        f"{result['recommended_action']} · {result['next_trigger']} · {state['next_wake']}",
        *result["critical_issues"],
        *result["pending_validation"],
    ]
    return evidence(
        db,
        "REPORT",
        dict(
            period=period,
            evaluation_id=result["evaluation_id"],
            content="\n\n".join(lines),
        ),
    )
