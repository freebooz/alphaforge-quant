"""Read a single database view for both HTTP and SSE. No market I/O or side effects."""
from datetime import datetime, timezone
import json

from . import free_daily
from .jobs import sql


def pipeline(db, centers, trade, device):
    rows = {r["key"]: r for r in centers}
    plan = sql(db, "SELECT body,note,updated_at FROM automation WHERE id=1").fetchone()
    cfg = json.loads(plan["body"]) if plan else {}
    gpu = cfg.get("gpu_research") or {}
    prices = free_daily.status(db, cfg) if free_daily.enabled(cfg) and cfg.get("seed") and cfg.get("axis") else {}
    prices = prices or {}
    state = sql(db, "SELECT evaluation,bridge FROM automation_state WHERE id=1").fetchone()
    assessment = json.loads(state["evaluation"] or "{}")
    op = assessment.get("autonomous_operation") or {}
    obs = assessment.get("observations") or {}
    counts = sql(db, """SELECT
        (SELECT max(seq) FROM business_events) AS cursor,
        (SELECT count(*) FROM model_registry WHERE state='paper') AS admitted,
        (SELECT count(*) FROM model_registry WHERE state='rejected') AS rejected,
        (SELECT count(*) FROM strategy_evidence) AS studies,
        (SELECT count(*) FROM historical_evidence) AS history,
        (SELECT count(*) FROM profit_evidence) AS validations,
        (SELECT count(*) FROM profit_triggers) AS triggers,
        (SELECT count(*) FROM strategy_mandates WHERE enabled=1 AND mode='observe') AS portfolios,
        (SELECT count(*) FROM strategy_mandates WHERE enabled=1 AND mode='rehearsal') AS rehearsals,
        (SELECT max(day) FROM strategy_sessions) AS last_session,
        (SELECT count(*) FROM automation_tasks WHERE status='BLOCKED' AND reason<>'STALE_BASELINE') AS blocked,
        (SELECT count(*) FROM investment_goals g WHERE NOT EXISTS
         (SELECT 1 FROM investment_reviews r WHERE r.revision=g.revision)) AS pending""").fetchone()
    stages = []

    def stage(key, name, page, value, detail, ready, *, fault=False, active=False):
        center = rows.get(key, {})
        status = "fault" if fault else "running" if active else "ok" if ready else "waiting"
        if center and not center["permitted"] and not fault:
            status = "paused"
            detail = center["state"] + " · " + detail
        stages.append(dict(key=key, name=name, page=page, value=str(value), detail=detail, status=status))

    day = cfg.get("day", "")
    backup = device.get("backup") or {}
    target = max(gpu.get("target") or "", prices.get("through") or "", day)
    lag = bool(target and day < target)
    latest = f"正式日线 {day or '未登记'} · 目标 {target or '待确认'}"
    if prices:
        latest += f" · 暂存量价 {prices.get('rows',0)}/{prices.get('expected',0)} · {prices.get('note','')}"
    if rows["data"]["failed"]:
        latest += " · " + rows["data"]["note"]
    stage("data", "正式行情", "market", day or "未配置", latest,
          bool(day) and not lag and rows["data"]["native"], fault=rows["data"]["failed"])
    sid = gpu.get("snapshot")
    frozen = bool(sid and gpu.get("through") == target)
    stage("snapshot", "训练快照", "snapshots", "已绑定" if frozen else "待核验",
          (sid if frozen else f"需 2100 日完整样本、历史成分、公司行为和用途授权 · inbox/research/{target}/"), frozen)
    for k, title, page in (("factor","因子研究","factors"), ("training","模型训练","jobs"),
                           ("strategy","策略研究","strategy"), ("backtest","历史回测","backtest"),
                           ("profit","独立验证","profit")):
        r = rows[k]
        note = r["note"] or "等待上游合格证据"
        value = r["state"]
        failed = r["failed"]
        ready = r.get("task_state") == "done" and r["native"] is not False
        if k == "strategy" and not r["native"]:
            note = "等待 V5 候选复核后登记研究计划，或在策略页配置" if value == "未配置计划" else "原生计划未启用，保留人工设置"
        if k == "strategy" and r["native"] and value == "空闲":
            recent = sql(db, """SELECT action,note FROM audit WHERE
                (job_id='strategy' AND action IN ('schedule','schedule-blocked'))
                OR action='strategy-submit' ORDER BY at_utc DESC LIMIT 1""").fetchone()
            if recent and recent["action"] == "schedule-blocked":
                note, value, ready = recent["note"], "等待数据", False
                r.update(note=note, state=value)
        if k == "training":
            note = gpu.get("note") or (plan["note"] if plan else note)
            if not r["running"] and r["native"] and r["permitted"]:
                value = {"waiting":"等待条件","backoff":"退避中","failed":"待复核","done":"已完成",
                         "cancelled":"已取消","paused":"已暂停"}.get(gpu.get("state"),value)
            ready = ready and (not gpu or gpu.get("state") == "done")
            if not r["running"] and not r["waiting"] and gpu.get("state") == "waiting" and r["state"] == "空闲":
                r.update(state="等待数据" if "快照" in note or "证据" in note else "等待条件", note=note)
                value = r["state"]
            if gpu.get("retry_at") and gpu.get("state") == "backoff":
                note += " · " + datetime.fromtimestamp(gpu["retry_at"], timezone.utc).isoformat()
            if device.get("train_device") == "cuda" and not device.get("gpu_available"):
                note += " · GPU 不可用"
                ready = False
        if k == "profit":
            note = f"上游复核 {counts['triggers']} · 独立验证 {counts['validations']} · " + note
        stage(k, title, page, value, note, ready, fault=failed or value.endswith("离线"),
              active=bool(r["running"]))
    stage("admission", "模型准入", "admission", f"{counts['admitted']} 在用",
          f"拒绝 {counts['rejected']} · 需独立验证、影子观察和准入审批", counts["admitted"])
    stage("portfolio", "连续组合", "portfolio", f"{counts['portfolios']} 观察",
          f"演练登记 {counts['rehearsals']} · 最近组合记录 {counts['last_session'] or '暂无'} · 观察需绑定及时行情",
          counts["portfolios"] and counts["last_session"])
    normal = [a for a in trade["accounts"] if a["status"] == "NORMAL" and a["mode"] in ("auto", "daily")]
    frozen = trade["mode"] == "FROZEN"
    stage("risk", "风险控制", "risk", "冻结" if frozen else "未冻结",
          trade["stop"].get("reason") or "仍按账户权限和逐单风控执行", not frozen, fault=frozen)
    stage("simulation", "模拟执行", "account",
          {"OFF":"已锁定","FROZEN":"冻结","REDUCE_ONLY":"仅减仓","PAPER_ENABLED":"有授权"}[trade["mode"]],
          f"正常自动账户 {len(normal)} · 需有效账户授权、及时行情和模型准入",
          trade["mode"] == "PAPER_ENABLED" and any(a["id"] == trade["account"] for a in normal))
    fault = any(a["status"] == "FAULT" for a in trade["accounts"]) or bool(obs.get("account_errors"))
    stage("ledger", "账务核验", "journal", "需复核" if fault else "已复算" if obs.get("accounts") else "待复算",
          f"模拟账户 {len(trade['accounts'])} · 最近评估 {assessment.get('evaluation_time') or '暂无'}",
          bool(obs.get("accounts")), fault=fault)
    stage("evolution", "自主评估", "resources", assessment.get("current_level") or "待评估",
          f"健康观测 {op.get('calendar_days') or 0} 天 · 阻塞任务 {counts['blocked']} · "
          + ("目标待审核" if counts["pending"] else "目标已登记" if assessment.get("investment_thresholds") else "投资目标待登记"),
          op.get("healthy") and not counts["blocked"] and assessment.get("investment_thresholds"),
          fault=rows["evolution"]["state"].endswith("离线"))
    stage("backup", "备份恢复", "resources", "已验证" if backup.get("available") else "需核验",
          ("最近恢复校验 " + backup["verified_at"] if backup.get("verified_at") else "等待首次恢复校验")
          + (" · 备份失败 " + backup["failed_at"] if backup.get("failed_at") else ""),
          backup.get("available"), fault=bool(backup.get("failure")))
    blocked = [s for s in stages if s["status"] in ("fault","waiting","paused")]
    return dict(stages=stages, blocked=len(blocked), faults=sum(s["status"] == "fault" for s in stages),
                target=target, updated=plan["updated_at"] if plan else None,
                next_collection=prices.get("next_check"), continuous_seconds=op.get("continuous_seconds"),
                health_samples=op.get("health_samples"), counts=dict(counts))
