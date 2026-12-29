"""Window-local predictions and licensed event observations for strategy research."""

import json
import os
import numpy as np
import torch
from . import data, jobs


def device(request):
    policy = os.getenv("AFQ_TRAIN_DEVICE", "auto")
    if request == "cuda" or policy == "cuda":
        if policy == "cpu" or not torch.cuda.is_available():
            raise ValueError("本任务需要 CUDA，请使用 GPU 研究工作进程")
        return "cuda"
    return "cuda" if policy == "auto" and torch.cuda.is_available() else "cpu"


@torch.inference_mode()
def fit(train, labels, test, backend):
    """Solve regularized logit by Newton steps, plus multi-output ridge (float64)."""
    x, y, z = [
        torch.as_tensor(a, dtype=torch.float64, device=backend)
        for a in (train, labels, test)
    ]
    n, k = x.shape
    penalty = torch.eye(k, device=backend, dtype=x.dtype)
    penalty[0, 0] = 0
    reg = penalty * (0.01 * n)
    coeff = torch.zeros(k, device=backend, dtype=x.dtype)
    target = (y[:, 0] > 0).to(x.dtype)
    for _ in range(18):
        prob = (x @ coeff).sigmoid()
        hessian = x.T @ (x * (prob * (1 - prob))[:, None]) + reg
        step = torch.linalg.solve(hessian, x.T @ (prob - target) + reg @ coeff)
        coeff -= step
        if step.abs().max().item() < 1e-8:
            break
    else:
        raise ValueError("滚动概率模型未收敛")
    beta = torch.linalg.solve(x.T @ x + 300 * penalty, x.T @ y)
    residual = float(torch.quantile((y[:, 0] - x @ beta[:, 0]).abs(), 0.9).item())
    if not torch.isfinite(beta).all() or not np.isfinite(residual):
        raise ValueError("滚动预测无效")
    return (
        coeff.tolist(),
        beta.tolist(),
        (z @ coeff).sigmoid().cpu().numpy(),
        (z @ beta).cpu().numpy(),
        residual,
    )


def events(symbols, clocks, *extra_uses):
    """No external requests. A result is usable only after analysis and publication."""
    from . import model_events as source
    from datetime import timedelta
    from bisect import bisect_left

    timeline = [source._time(v) for v in clocks]
    permitted = {
        s
        for s in source.SOURCES
        if source._allowed(
            s, "factor", "training", "backtest", "validation", *extra_uses
        )
    }
    known = {}
    if not permitted:
        return known
    with jobs.connect() as db:
        for r in jobs.sql(
            db,
            """SELECT c.id,c.event_id,c.provider,c.symbol,c.published,c.started,
            r.finished,r.body,r.sha FROM model_event_calls c JOIN model_event_results r
            ON r.call_id=c.id WHERE r.state='COMPLETED' AND r.cost IS NOT NULL ORDER BY r.finished,c.id""",
        ):
            if r["provider"] not in permitted or r["symbol"] not in symbols:
                continue
            if data.digest(r["body"].encode()) != r["sha"]:
                raise ValueError("事件分析摘要不符")
            a = json.loads(r["body"])
            if (
                a["analysis_id"],
                a["event_id"],
                a["instrument_id"],
                a["analysis_time"],
            ) != (r["id"], r["event_id"], r["symbol"], r["finished"]):
                raise ValueError("事件分析与原始证券或时点不符")
            start, call, end = map(
                source._time, (r["published"], r["started"], r["finished"])
            )
            if (
                not start <= call <= end
                or a["insufficient_evidence"]
                or a["contradictions"]
                or not a["supporting_evidence"]
                or not 0.7 <= a.get("confidence", 0) <= 1
            ):
                continue
            expiry = start + timedelta(days=min(20, a["impact_horizon_days"]))
            direction = (
                -1
                if a["risk_change"] >= 0.5 or a["expected_direction"] == "NEGATIVE"
                else int(
                    a["expected_direction"] == "POSITIVE" and a["risk_change"] <= 0
                )
            )
            if not direction:
                continue
            j = symbols.index(r["symbol"])
            for i in range(bisect_left(timeline, end), bisect_left(timeline, expiry)):
                if known.get((i, j), {}).get("direction") != -1:
                    known[i, j] = dict(
                        id=r["id"],
                        sha=r["sha"],
                        available=r["finished"],
                        direction=direction,
                    )
    return known
