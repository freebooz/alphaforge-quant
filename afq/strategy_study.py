"""Bounded evolutionary search. Only the development interval can affect offspring."""

import gzip
import random
import time
from dataclasses import asdict
import numpy as np

from . import jobs, opex, resources, strategy_data, strategy_validation, trials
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
    allocation=["equal", "risk", "inverse_vol"],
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


def evolve(plan, parents, backtest, check, exclude=()):
    rng = random.Random(plan.seed)
    trials_log = []
    seen = {preset(name).key() for name in NAMES}
    seen.update(exclude)

    def test(rule, generation, parents, change):
        out = backtest(rule)
        trial = dict(
            id=rule.key(),
            rule=rule.model_dump(),
            generation=generation,
            parents=parents,
            change=change,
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


def run(config, path, check):
    started = time.monotonic()
    cpu = time.process_time()
    peak = 0

    def sample():
        nonlocal peak
        peak = max(peak, resources.resident_mb() or 0)

    plan = Plan(**config["plan"])
    d = strategy_data.prepare(jobs.ROOT, plan, check)
    sample()
    if d.meta["sha256"] != config["sha"] or config["engine"] != VERSION:
        raise ValueError("数据或计算版本变化")
    a, b = d.windows["validation"]
    with jobs.connect() as db:
        expenses = opex.coverage(db, d.days[a], d.days[b - 1])
    fixed = {k: preset(k) for k in BASELINES}
    fixed.update({k: Rule(**v["rule"]) for k, v in config["manual"].items()})
    parents = [fixed[k] for k in ("adaptive", "multi")] + [
        fixed[k] for k in config["manual"] if "hold" not in fixed[k].legs
    ]
    log, best = evolve(
        plan,
        parents,
        lambda rule: replay(d, rule, d.windows["search"], check=check),
        check,
        exclude=(config.get("lineage") or {}).get("exclude", ()),
    )
    fixed["challenger"] = Rule(**best["rule"])
    fixed["blend"] = Rule(legs=["ma", "multi", "adaptive"], staged=True)
    names = {**NAMES, "blend": "三策略组合"}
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
        alt = Rule(
            **dict(
                rule.model_dump(),
                stop=rule.stop + 25
                if rule.stop + 25 < min(801, rule.profit)
                else max(100, rule.stop - 25),
            )
        )
        row["neighbor"] = replay(d, alt, (a, b), check=check)["metrics"]
        row["neighbor_stop"] = alt.stop
        rows[key] = row
    for key, row in rows.items():
        row["validation_result"] = strategy_validation.evaluate(
            row, rows["hold"], attempts, expenses
        )
    comparator = "previous" if config.get("lineage") else "adaptive"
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
    if trials.protected(d.days[0], d.days[-1]):
        raise ValueError("前瞻保护区已更新，终止发布")
    return dict(
        created=utc(),
        meta=d.meta,
        config=config,
        windows={k: d.days[a:b] for k, (a, b) in d.windows.items()},
        models=d.cards,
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
            cpu_seconds=time.process_time() - cpu,
            rust=hasattr(CORE, "risk_lot"),
            memory_mb=resources.resident_mb(),
            sampled_peak_mb=peak,
            gpu_used=False,
        ),
    )
