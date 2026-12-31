"""Bounded evolutionary search. Only the development interval can affect offspring."""

import gzip
import random
import time
from dataclasses import asdict
import numpy as np

from . import (
    jobs,
    opex,
    resources,
    strategy_data,
    strategy_validation,
    trials,
    strategy_audit,
)
from .data import atomic, digest, utc
from .execution import CORE
from .policy import COST_BP, FEE, CAPITAL
from .strategy_rules import BASELINES, NAMES, Rule, Plan, preset, encode, VERSION
from .strategy_engine import replay
from .strategy_risk import LIMITS

SPACE = dict(
    stop=[300, 400, 500, 650],
    profit=[850, 1050, 1300, 1600],
    trail=[350, 500, 650, 800],
    interval=[3, 5, 10],
    days=[15, 25, 40, 60],
    weight=[500, 700, 850, 950],
    threshold=[52, 55, 58, 62],
    edge=[15, 35, 60],
    allocation=[
        "equal",
        "risk",
        "inverse_vol",
        "mean_variance",
        "risk_parity",
        "min_variance",
        "target_vol",
        "factor_score",
        "ai_return",
        "max_diversification",
        "hrp",
        "black_litterman",
        "cvar",
    ],
    staged=[True, False],
    dynamic=[True, False],
)


def score(book, rule, objective):
    m = book["metrics"]
    splits = partition(book["nav"])
    if book["frozen"] or m["closed"] < 10:
        return -10.0
    penalty = 2 if objective == "defensive" else 1
    cost = 0.003 if objective == "low_turnover" else 0.001
    return float(
        m["net_return"]
        - penalty * (m["max_drawdown"] - m["cvar"])
        - cost * m["turnover"]
        + 0.01 * (m["sharpe"] or 0)
        - np.std(splits)
        - 0.002 * len(rule.legs)
    )


def partition(nav):
    ends = np.linspace(0, len(nav) - 1, 4, dtype=int)
    return [nav[b] / nav[a] - 1 for a, b in zip(ends, ends[1:])]


def propose(plan, rng, history, seen, cursor):
    """Bounded acquisition on the development window, no holdout observations."""
    options = {}
    for pos in range(64):
        if plan.method == "grid":
            n = cursor + pos
            spec = {"legs": [plan.pool[n % len(plan.pool)]]}
            n //= len(plan.pool)
            for key in (
                "allocation",
                "interval",
                "stop",
                "weight",
                "trail",
                "days",
                "profit",
            ):
                spec[key] = SPACE[key][n % len(SPACE[key])]
                n //= len(SPACE[key])
        else:
            spec = {k: rng.choice(values) for k, values in SPACE.items()}
            spec["legs"] = rng.sample(plan.pool, rng.randint(1, min(3, len(plan.pool))))
        rule = Rule(**spec)
        if rule.key() not in seen:
            options[rule.key()] = rule
            if plan.method != "bayesian":
                return rule
    if not options:
        return None

    def vector(spec):
        return (
            [float(k in spec["legs"]) for k in NAMES]
            + [float(k == spec["allocation"]) for k in SPACE["allocation"]]
            + [spec[k] / max(SPACE[k]) for k in SPACE if k != "allocation"]
        )

    def kernel(a, b):
        return np.exp(-0.5 * ((a[:, None] - b[None, :]) ** 2).sum(-1))

    x = np.asarray([vector(t["rule"]) for t in history])
    y = np.asarray([max(-1.0, t["score"]) for t in history])
    z = np.asarray([vector(r.model_dump()) for r in options.values()])
    gram = kernel(x, x) + np.eye(len(x)) * 0.01
    cross = kernel(z, x)
    sol = np.linalg.solve(gram, cross.T)
    variance = np.maximum(0, 1 - (cross * sol.T).sum(1))
    acquisition = (y - y.mean()) @ sol + 0.2 * np.sqrt(variance)
    return list(options.values())[int(acquisition.argmax())]


def evolve(plan, parents, backtest, check, exclude=()):
    rng = random.Random(plan.seed)
    trials_log = []
    seen = {preset(name).key() for name in NAMES}
    seen.update(exclude)

    def test(rule, generation, parents, change):
        hypothesis = f"{change} · {rule.allocation} · 持有上限 {rule.days} 日 · 检验扣费收益与风险"
        out = backtest(rule)
        trial = dict(
            id=rule.key(),
            rule=rule.model_dump(),
            generation=generation,
            parents=parents,
            change=change,
            hypothesis=hypothesis,
            score=score(out, rule, plan.objective),
            metrics=out["metrics"],
            triggers=out["triggers"],
        )
        trials_log.append(trial)
        seen.add(trial["id"])
        return trial

    pool = [test(r, 0, [], "对照") for r in parents]
    stale = 0
    for generation in range(1, plan.generations + 1):
        top = sorted(pool, key=lambda x: -x["score"])[: max(2, plan.population // 2)]
        children = []
        for _ in range(plan.population * 15):
            if len(children) == plan.population:
                break
            if plan.method != "evolution":
                rule = propose(
                    plan,
                    rng,
                    trials_log,
                    seen,
                    (generation - 1) * plan.population + len(children),
                )
                if rule is None:
                    break
                check(f"第 {generation} 代 · 候选 {len(children) + 1}")
                children.append(
                    test(
                        rule,
                        generation,
                        [],
                        {
                            "random": "随机组合",
                            "grid": "分层网格",
                            "bayesian": "高斯过程选参",
                        }[plan.method],
                    )
                )
                continue
            a, b = rng.choices(top, k=2)
            spec = {k: rng.choice([a, b])["rule"][k] for k in a["rule"]}
            legs = sorted(
                set(a["rule"]["legs"] + b["rule"]["legs"]).intersection(plan.pool)
            )
            spec["legs"] = (
                rng.sample(legs, min(2, len(legs))) if generation > 1 and legs else []
            )
            spec["legs"] = sorted(
                set(spec["legs"] + rng.sample(plan.pool, rng.randint(1, 2)))
            )
            spec["mode"] = rng.choice(["all", "any"])
            for k in rng.sample(list(SPACE), k=5):
                spec[k] = rng.choice(SPACE[k])
            change = "规则交叉与参数扰动"
            if a["metrics"]["turnover"] > 12:
                spec["interval"] = 10
                change = "高换手，延长调仓间隔"
            elif a["triggers"].get("止损", 0) > a["triggers"].get("止盈", 0):
                spec.update(dynamic=True, weight=min(700, spec["weight"]))
                change = "止损多于止盈，限制单股目标并启用 ATR"
            try:
                rule = Rule(**spec)
            except ValueError:
                continue
            if rule.key() in seen:
                continue
            check(f"第 {generation} 代 · 候选 {len(children) + 1}")
            children.append(test(rule, generation, [a["id"], b["id"]], change))
        if not children:
            break
        stale = stale + 1 if max(c["score"] for c in children) <= top[0]["score"] else 0
        pool.extend(children)
        if stale >= plan.patience:
            break
    generated = [t for t in trials_log if t["generation"]]
    if not generated:
        raise ValueError("没有合法的新候选")
    return trials_log, max(generated, key=lambda t: t["score"])


def sleeve_budget(books):
    """Freeze conservative relative budgets before validation. Shrink to equal risk."""
    series = np.column_stack(
        [np.diff(v["nav"]) / np.asarray(v["nav"][:-1]) for v in books.values()]
    )
    vol = series.std(0)
    cov = np.atleast_2d(np.cov(series.T))
    risk = (0.5 * vol**2 + 0.5 * np.maximum(0, cov).mean(1)) ** 0.5
    quality = np.clip(series.mean(0) / np.maximum(vol, 0.0001) * np.sqrt(252), -1, 1)
    scores = (1 + 0.25 * quality) / np.maximum(0.001, risk)
    scores = np.where(vol > 0, scores, 0)
    shares = 0.5 / len(books) + 0.5 * scores / max(scores.sum(), 1e-9)
    return {name: max(1, round(float(v) * 10000)) for name, v in zip(books, shares)}


def run(config, path, check):
    started = time.monotonic()
    cpu = resources.cpu_seconds()
    peak = 0

    def sample():
        nonlocal peak
        peak = max(peak, resources.resident_mb() or 0)

    plan = Plan(**config["plan"])
    d = strategy_data.prepare(jobs.data_root(), plan, check)

    sample()
    if d.meta["sha256"] != config["sha"] or config["engine"] != VERSION:
        raise ValueError("数据或计算版本变化")
    a, b = d.windows["validation"]
    with jobs.connect() as db:
        expenses = opex.coverage(db, d.days[a], d.days[b - 1])
    fixed = {k: preset(k) for k in BASELINES}
    fixed["rotation"] = preset("rotation")
    fixed["event"] = preset("event")
    if d.statements:
        fixed.update({k: preset(k) for k in ("value", "growth", "quality")})
    fixed.update({k: Rule(**v["rule"]) for k, v in config["manual"].items()})
    parents = [fixed[k] for k in ("adaptive", "multi")] + [
        fixed[k] for k in config["manual"] if "hold" not in fixed[k].legs
    ]
    log, best = evolve(
        plan,
        parents,
        lambda rule: replay(d, rule, d.windows["search"], check=check),
        check,
        exclude=(config.get("lineage") or config.get("evolution") or {}).get(
            "exclude", ()
        ),
    )
    fixed["challenger"] = Rule(**best["rule"])
    fixed["blend"] = Rule(
        legs=["ma", "multi", "adaptive"], staged=True, allocation="mean_variance"
    )
    blend = fixed["blend"]
    dev = {k: replay(d, fixed[k], d.windows["search"], check=check) for k in blend.legs}
    weights = sleeve_budget(dev)
    d.sleeve_weights = {blend.key(): weights}
    names = {**NAMES, "blend": "三策略风险组合"}
    rows = {}
    attempts = config["prior"] + len(log) + len(fixed)
    for key, rule in fixed.items():
        check(
            "验证 · "
            + names.get(key, config["manual"].get(key, {}).get("name", "进化候选"))
        )
        traces = {}
        row = dict(
            name=names.get(key, config["manual"].get(key, {}).get("name", "进化候选")),
            id=rule.key(),
            rule=rule.model_dump(),
        )
        for phase in ("validation", "shadow"):
            records = []
            result = replay(
                d, rule, d.windows[phase], trace=records.append, check=check
            )
            first, stop = d.windows[phase]
            result["audit"] = strategy_audit.verify(
                records, CAPITAL, FEE, COST_BP, d.cards, plan.snapshot
            )
            if phase == "shadow":
                from .strategy_simulation import simulate

                result["simulation"] = simulate(d, records, rule, check)
                for record in records:
                    record["simulation"] = []
                lookup = {r["day"]: r for r in records}
                for receipt in result["simulation"].pop("receipts"):
                    lookup[receipt["day"]]["simulation"].append(receipt)
            result["opportunities"] = strategy_audit.opportunities(
                records, plan.horizon
            )
            result["diagnostics"] = strategy_audit.diagnostics(
                result, d.ref_returns[first + 1 : stop]
            )
            sample()
            payload = gzip.compress(encode(records).encode(), compresslevel=3, mtime=0)
            seal = digest(payload)
            atomic(path / (seal + ".json.gz"), payload)
            traces[phase] = seal
            row[phase] = result
        row["traces"] = traces
        row["decay"] = (
            row["shadow"]["metrics"]["net_return"]
            - row["validation"]["metrics"]["net_return"]
        )
        row["folds"] = partition(row["validation"]["nav"])
        row["stress"] = replay(
            d, rule, (a, b), fee=3 * FEE, bps=3 * COST_BP, capacity=0.5, check=check
        )["metrics"]
        row["capacity"] = replay(
            d, rule, (a, b), capital=5 * CAPITAL, capacity=0.25, check=check
        )["metrics"]
        alt = Rule(
            **dict(
                rule.model_dump(),
                stop=rule.stop + 25
                if rule.stop + 25 < min(801, rule.profit)
                else max(100, rule.stop - 25),
            )
        )
        if key == "blend":
            d.sleeve_weights[alt.key()] = weights
        row["neighbor"] = replay(d, alt, (a, b), check=check)["metrics"]
        row["neighbor_stop"] = alt.stop
        rows[key] = row
    for key, row in rows.items():
        row["validation_result"] = strategy_validation.evaluate(
            row, rows["hold"], attempts, expenses
        )
    comparator = (
        "previous"
        if config.get("lineage")
        else "incumbent"
        if config.get("evolution")
        else "adaptive"
    )
    base = rows[comparator]
    challenger = rows["challenger"]
    from .research import bootstrap

    competition = {
        k: bootstrap(
            challenger[k]["nav"], base[k]["nav"], reps=5000, alpha=0.05 / attempts
        )
        for k in ("validation", "shadow")
    }
    delta = {
        k: {
            stat: challenger[k]["metrics"][stat] - base[k]["metrics"][stat]
            for stat in ("net_return", "max_drawdown", "turnover")
        }
        for k in ("validation", "shadow")
    }
    registration = config.get("registration", {})
    improvement = all(
        competition[k]["low"] > 0
        and delta[k]["net_return"] >= registration.get("minimum_gain", 0.005)
        and delta[k]["max_drawdown"] <= 0
        for k in competition
    )
    if not improvement:
        challenger["validation_result"]["blockers"].append(
            "对照增益下界、最低改善或回撤条件未通过"
        )
        challenger["validation_result"]["research_passed"] = False
    if trials.protected(d.days[0], d.days[-1]):
        raise ValueError("前瞻保护区已更新，终止发布")
    return dict(
        created=utc(),
        meta=d.meta,
        config=config,
        windows={k: d.days[a:b] for k, (a, b) in d.windows.items()},
        models=d.cards,
        event_observations=len(d.events),
        statement_observations=len(d.statements),
        capacity_multiple=5,
        blend_weights=weights,
        improvement=improvement,
        factors=d.factors,
        limits=asdict(LIMITS),
        capital=CAPITAL,
        fee=FEE,
        bps=COST_BP,
        search=log,
        space=SPACE,
        selected=best["id"],
        attempts=attempts,
        results=rows,
        delta=delta,
        comparator=comparator,
        competition=competition,
        expenses=expenses,
        generated=sum(bool(t["generation"]) for t in log),
        qualified=sum(row["validation_result"]["passed"] for row in rows.values()),
        research_passed=sum(
            row["validation_result"]["research_passed"] for row in rows.values()
        ),
        decision="仅研究，保留原版本及账户",
        runtime=dict(
            seconds=time.monotonic() - started,
            cpu_seconds=resources.elapsed_cpu(cpu),
            rust=hasattr(CORE, "risk_lot"),
            memory_mb=resources.resident_mb(),
            sampled_peak_mb=peak,
            gpu_used=d.backend == "cuda",
            device=d.backend,
            variance_rust=hasattr(CORE, "variance_room"),
            gpu_name=resources.training_gpu()["gpu_name"] if d.backend == "cuda" else None,
            gpu_allocated_mb=resources.native.allocated_mb(peak=True)
            if d.backend == "cuda"
            else None,
        ),
    )
