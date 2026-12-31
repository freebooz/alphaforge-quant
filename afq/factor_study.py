"""Development-only factor trials. Search, screening and a chronological audit are disjoint.
No experimental score can enter the registry or paper ledger.
"""

from .rooms import current as room_context
import random
import re
import time

import numpy as np
import pandas as pd
from scipy.stats import ttest_1samp, rankdata

from . import center_rights, jobs, outcomes, research, trials, validation
from .data import atomic, digest, features, load, reopen, save, utc, validate
from .factor_engine import ENGINE, HORIZONS, Store, Engine, define, parse, presets
from .factor_jobs import PROTOCOL, PURPOSES, encode
from .policy import TARGET

SCORE = (20, 15, 15, 10, 10, 10, 5, 5, 5, 5)
START = 255


def avg(x):
    x = np.asarray(x)
    x = x[np.isfinite(x)]
    return float(x.mean()) if len(x) else None


def auc(truth, probability):
    n = int(truth.sum())
    if n in (0, len(truth)):
        return None
    return float(
        (rankdata(probability)[truth].sum() - n * (n + 1) / 2) / (n * (len(truth) - n))
    )


def corr(x, y):
    m = np.isfinite(x) & np.isfinite(y)
    count = m.sum(1)

    def center(a):
        b = np.where(m, a, 0.0)
        return np.where(m, b - b.sum(1, keepdims=True) / count.clip(1)[:, None], 0.0)

    a, b = center(x), center(y)
    den = np.sqrt((a * a).sum(1) * (b * b).sum(1))
    return np.divide(
        (a * b).sum(1),
        den,
        out=np.full(len(x), np.nan),
        where=(count >= 3) & (den > 1e-14),
    )


def ranks(a):
    return pd.DataFrame(a).rank(axis=1, pct=True).to_numpy()


def rank_ic(x, y):
    good = np.isfinite(x) & np.isfinite(y)
    return corr(ranks(np.where(good, x, np.nan)), ranks(np.where(good, y, np.nan)))


def group_analysis(x, y, h, k=5):
    # Bin on values visible at the decision, not availability of later returns.
    good = np.isfinite(x)
    order = ranks(np.where(good, x, np.nan))
    eligible = (good.sum(1) >= k) & (
        np.nan_to_num(order, nan=0).max(1) > np.where(good, order, 1).min(1)
    )
    bins = np.ceil(order * k - 1e-10)
    returns, counts = [], []
    for i in range(1, k + 1):
        use = (bins == i) & eligible[:, None]
        count = use.sum(1)
        counts.append(count)
        returns.append(
            np.where(count, np.where(use, y, 0.0).sum(1) / count.clip(1), np.nan)
        )
    a = np.array(returns).T
    valid = np.isfinite(a).all(1)
    if not valid.any():
        return [], {}
    means = a[valid].mean(0)
    use = valid & (np.arange(len(a)) % h == 0)
    observed = a[use]
    nav = np.vstack([np.ones(k), np.cumprod(1 + observed, axis=0)])
    counts = np.array(counts).T
    baseline = np.average(a[valid], axis=1, weights=counts[valid])
    return means.tolist(), dict(
        dates=int(valid.sum()),
        periods=int(use.sum()),
        count=counts[valid].mean(0).tolist(),
        excess=(means - baseline.mean()).tolist(),
        volatility=a[valid].std(0).tolist(),
        cumulative=(nav[-1] - 1).tolist() if len(observed) else [],
        drawdown=(1 - nav / np.maximum.accumulate(nav, axis=0)).max(0).tolist()
        if len(observed)
        else [],
        monotonicity=float(np.mean(np.diff(means) > 0)),
        short_executable=False,
    )


def groups(x, y, k=5):
    return group_analysis(x, y, 1, k)[0]


def block_interval(values, h, seed=311, reps=500):
    # Circular blocks preserve the dates of missing observations and overlap.
    block = max(20, h)
    if np.isfinite(values).sum() < 3 * block:
        return None
    rng = np.random.default_rng(seed)
    total = np.zeros(reps)
    count = np.zeros(reps)
    n = len(values)
    for offset in range(0, n, block):
        start = rng.integers(0, n, (reps, 1))
        sample = values[(start + np.arange(min(block, n - offset))) % n]
        total += np.nansum(sample, axis=1)
        count += np.isfinite(sample).sum(1)
    lo, hi = np.quantile(total[count > 0] / count[count > 0], [0.025, 0.975])
    return dict(block=block, reps=reps, low=float(lo), high=float(hi))


def stats(x, y, h):
    a = corr(x, y)
    r = rank_ic(x, y)
    z = r[np.isfinite(r)]
    # Fixed non-overlapping origins; never compress missing days before sampling.
    clean = r[::h]
    clean = clean[np.isfinite(clean)]
    p = (
        float(ttest_1samp(clean, 0).pvalue)
        if len(clean) >= 10 and clean.std() > 1e-10
        else 1.0
    )
    return dict(
        ic=avg(a),
        ic_sd=float(np.nanstd(a)) if np.isfinite(a).any() else None,
        ic_positive=avg(a[np.isfinite(a)] > 0),
        rank=avg(r),
        days=len(z),
        sd=float(z.std()) if len(z) else None,
        positive=avg(z > 0),
        icir=float(z.mean() / z.std()) if len(z) and z.std() > 1e-10 else None,
        p=p,
        periods=len(clean),
    )


def objectives(x, y):
    r = rank_ic(x, y)
    if np.isfinite(r).sum() < 80:
        return 0
    return abs(avg(r)) * max(
        0, 1 - np.nanstd([avg(a) or 0 for a in np.array_split(r, 3)]) * 2
    )


def sensitivity(d, store, y, split, end, h, direction):
    """Perturb a single simple lookback without selecting the best variant."""
    match = re.fullmatch(r"(-?[a-z_]+\([a-z_]+,)([0-9]+)\)", d["expr"])
    if not match or int(match[2]) < 3:
        return {}
    window = int(match[2])
    delta = max(1, round(window * 0.1))
    values = {}
    # Materialize the screening prefix only. No alternative can enter the catalog here.
    active = store.active[: end - h]
    engine = Engine({k: v.iloc[: end - h] for k, v in store.fields.items()}, active)
    for w in (window - delta, window + delta):
        if w > 504:
            continue
        node = parse(match[1] + str(w) + ")")
        x = engine.compute(node).where(active).to_numpy(dtype=float, na_value=np.nan)
        values[str(w)] = avg(rank_ic(x[split:] * direction, y[split : end - h]))
    return values


def evolve(cfg, definitions, read, target, active, split, check):
    rng = random.Random(cfg["seed"])
    known = set(d["id"] for d in definitions)
    h = cfg["horizon"]
    train = slice(START, split - h - 5)

    def fitness(d):
        a = read(d)[train]
        return float(
            objectives(a, target[train])
            * np.isfinite(a).sum()
            / max(1, active[train].sum())
            / (1 + len(d["expr"]) / 400)
        )

    pool = [
        (fitness(d), d)
        for d in definitions
        if d["category"] != "市场环境" and d["window"] <= 250
    ]
    log = []
    if len(pool) < 2:
        raise ValueError("符合进化条件的基础因子不足")
    for g in range(cfg["generations"]):
        check("进化第 %d 代" % (g + 1))
        top = sorted(pool, key=lambda t: -t[0])[:8]
        made = []
        rejected = []
        attempts = 0
        while len(made) < cfg["population"] and attempts < cfg["population"] * 12:
            attempts += 1
            w = rng.choice(cfg["windows"])
            a, b = rng.sample(top, 2)
            field = rng.choice(cfg["fields"])
            op = rng.choice(cfg["operators"])
            expr = {
                "cross": f"rank({a[1]['expr']}){rng.choice('+-*')}rank({b[1]['expr']})",
                "corr": f"corr({field},ret,{w})",
                "z": f"z({field},{w})",
                "reverse": f"-pct({field},{w})",
                "smooth": f"mean(rank({a[1]['expr']}),{w})",
                "change": f"diff(rank({field}),{w})",
            }[op]
            if len(expr) > 160 or (op == "corr" and field == "ret"):
                rejected.append(dict(expr=expr, reason="表达式长度或自相关限制"))
                continue
            try:
                d = define(
                    f"G{g + 1} · {len(made) + 1}",
                    "自动挖掘",
                    expr,
                    "遗传搜索",
                    generation=g + 1,
                    parents=[a[1]["id"], b[1]["id"]]
                    if op == "cross"
                    else [a[1]["id"]]
                    if op == "smooth"
                    else [],
                )
            except ValueError as exc:
                rejected.append(dict(expr=expr, reason=str(exc)))
                continue
            if d["id"] in known or d["window"] > 252:
                rejected.append(dict(expr=expr, reason="已测试或回看超限"))
                continue
            known.add(d["id"])
            score = fitness(d)
            made.append(d)
            pool.append((score, d))
        definitions.extend(made)
        log.append(
            dict(
                generation=g + 1,
                attempts=attempts,
                created=len(made),
                rejected=rejected,
                accepted=[d["id"] for d in made],
                parents=[k[1]["id"] for k in top],
                best=max(x for x, d in pool),
            )
        )
    return log


def market_history(root, end):
    try:
        center_rights.require(("cboe",), "factor", "validation")
    except ValueError:
        return None
    file = root / "history" / "latest.json"
    if not file.exists():
        return None
    m = load(file)
    path = file.parent / m["snapshot"] / "SPX.csv"
    if not path.is_file() or digest(path.read_bytes()) != m["checksums"]["SPX.csv"]:
        return None
    frame = pd.read_csv(path)
    frame = frame.loc[frame.date <= end].copy()
    if (
        len(frame) < 275
        or not frame.date.is_monotonic_increasing
        or not frame.date.is_unique
    ):
        return None
    # Mixed releases may include unlicensed gap fills. Do not infer usage rights.
    if "source" not in frame or set(frame.source) != {"Cboe SPX"}:
        return None
    x = frame.close.pct_change(250)
    y = frame.close.shift(-20) / frame.close - 1
    if not np.isfinite(x.corr(y)):
        return None
    return dict(
        source=m["snapshot"],
        start=frame.date.iloc[0],
        end=frame.date.iloc[-1],
        n=len(frame),
        observations=int((x.notna() & y.notna()).sum()),
        trend_ic=float(x.corr(y)),
    )


def backtest(panel, a, start, end, base, full=False):
    if not np.isfinite(a[start:end]).all():
        return None
    pred = {"ensemble": a}
    run = research.replay(panel, pred, start, end - 1, "ensemble", target=TARGET)
    books = dict(ensemble=run, equal=base)
    c = validation.compare(
        {k: dict(metrics=v["metrics"], frozen=v["frozen"]) for k, v in books.items()}
    )
    result = dict(
        metrics=run["metrics"],
        excess=c["excess"],
        passed=c["passed"],
        frozen=run["frozen"],
    )
    if full:
        grid = validation.cost_scenarios(
            panel, pred, start, end, books, strategies=("ensemble", "equal")
        )
        stress, _ = validation.execution_stress(
            panel, pred, start, end, lambda: None, None
        )
        result.update(
            gross_return=grid["0"]["strategies"]["ensemble"]["metrics"]["net_return"],
            stress_passed=bool(
                all(t["passed"] for k, t in grid.items() if k != "0")
                and all(t["passed"] for t in stress.values())
            ),
            costs={k: t["excess"] for k, t in grid.items()},
            stress={k: t["passed"] for k, t in stress.items()},
            interval=research.bootstrap(run["nav"], base["nav"]),
            decisions=run["decisions"],
            fills=run["events"],
            curve=run["nav"],
            baseline=base["nav"],
        )
    return result


def evaluate(d, raw, labels, active, panel, split, stop, h, trials_count, base):
    # Direction, transform and thresholds use only information preceding validation.
    valid = slice(split, stop - h)
    train = slice(START, split - h - 5)
    y = labels[h]
    initial = avg(rank_ic(raw[train], y[train]))
    direction = -1 if initial is not None and initial < 0 else 1
    x = direction * raw
    decay = {
        str(k): stats(x[split : stop - k], v[split : stop - k], k)
        for k, v in labels.items()
    }
    s = decay[str(h)]
    r = rank_ic(x[valid], y[valid])
    coverage = float(np.isfinite(x[valid]).sum() / max(1, active[valid].sum()))
    spy = panel["close"][room_context.get().benchmark]
    returns = (spy + panel["dividend"][room_context.get().benchmark]) * panel["split"][room_context.get().benchmark] / spy.shift()
    trend = returns.cumprod().pct_change(60, fill_method=None).iloc[valid]
    vol = returns.rolling(20).std()
    threshold = vol.shift().rolling(120).median().iloc[valid]
    regimes = {
        label: avg(r[mask])
        for label, mask in [
            ("上涨", trend > 0.05),
            ("下跌", trend < -0.05),
            ("震荡", trend.abs() <= 0.05),
            ("高波动", vol.iloc[valid] > threshold),
            ("低波动", vol.iloc[valid] <= threshold),
        ]
    }
    years = trend.index.year
    annual = {str(year): avg(r[years == year]) for year in sorted(set(years))}
    roll = pd.Series(r).rolling(60, min_periods=40).mean()
    blocks = [avg(b) for b in np.array_split(r, 3)]
    stability = float(np.mean([(v or 0) > 0 for v in blocks]))
    decline = all(v is not None and v < 0 for v in blocks[-2:])
    reasons = []
    if coverage < 0.9:
        reasons.append("覆盖不足")
    if s["periods"] < 10 or not s["days"]:
        reasons.append("截面或成熟区间不足")
    if initial is None or (s["rank"] or 0) <= 0:
        reasons.append("未保持训练方向")
    if stability < 2 / 3:
        reasons.append("分段不稳定")
    adjusted = min(1.0, s["p"] * trials_count)
    interval = block_interval(r, h)
    if interval is None or interval["low"] <= 0:
        reasons.append("分块区间不足或覆盖零")
    if adjusted >= 0.05:
        reasons.append("多重校正未通过")
    # Nonmembers receive a non-tradable sentinel only at the replay boundary.
    book = None
    if initial is not None and s["days"]:
        book = backtest(panel, np.where(active, x, -1e30), split, stop, base)
    if not book or not book["passed"]:
        reasons.append("成本或回撤未通过")
    group, grouped = group_analysis(x[valid], y[valid], h)
    return dict(
        **d,
        initial=initial,
        direction=direction,
        coverage=coverage,
        **s,
        decay=decay,
        blocks=blocks,
        groups=group,
        grouped=grouped,
        rank_interval=interval,
        spread=group[-1] - group[0] if group else None,
        rolling=[float(z) for z in roll.iloc[59::10] if np.isfinite(z)],
        annual=annual,
        regimes=regimes,
        stability=stability,
        adjusted=adjusted,
        decline=decline,
        veto=reasons,
        backtest=book,
    )


def screen(rows, read, split, stop, h, weights, attempts=None):
    # No final audit data in duplicate detection, scoring, direction or selection.
    chosen = []
    references, ordinal = [], []
    running = 1.0
    for i, row in reversed(
        list(enumerate(sorted(rows, key=lambda d: d["p"]), start=1))
    ):
        running = min(running, row["p"] * (attempts or len(rows)) / i)
        row["fdr"] = running
    if len(weights) == 8:
        pred, stable, cost, risk, independent, environment, coverage, complexity = (
            weights
        )
        weights = [
            pred,
            stable,
            risk,
            environment,
            independent,
            cost,
            0,
            0,
            coverage,
            complexity,
        ]
    for r in sorted(
        rows,
        key=lambda r: (
            len(r["veto"]),
            -abs(r["rank"] or 0),
            -r["coverage"],
            len(r["expr"]),
        ),
    ):
        a = read(r)[split : stop - h]
        a_rank = ranks(a)
        coeff = [
            max(avg(np.abs(corr(a, b))) or 0, avg(np.abs(corr(a_rank, c))) or 0)
            for b, c in zip(references, ordinal)
        ]
        maximum = max(coeff, default=0.0)
        r["dependence"] = maximum
        if maximum >= 0.95:
            r["duplicate"] = chosen[int(np.argmax(np.abs(coeff)))]["name"]
            r["veto"].append("高度相关")
        elif (
            r["days"] and r["coverage"] >= 0.95 and (not r["veto"] or len(chosen) < 16)
        ):
            references.append(a)
            ordinal.append(a_rank)
            chosen.append(r)
        book = r["backtest"]
        risk = max(0, 1 - book["metrics"]["max_drawdown"] / 0.25) if book else 0
        environment = np.mean([(v or 0) > 0 for v in r["regimes"].values()])
        # No points for unreviewed economic hypotheses or untested parameter shifts.
        subs = [
            np.clip((r["rank"] or 0) * 10, 0, 1),
            r["stability"],
            risk
            * float(
                np.clip(((book or {}).get("metrics", {}).get("sharpe") or 0) / 2, 0, 1)
            ),
            environment,
            1 - maximum,
            int(bool(book and book["passed"])),
            r.get("robustness", 0),
            0,
            r["coverage"],
            1 / (1 + len(r["expr"]) / 80),
        ]
        r["components"] = [float(v) for v in subs]
        r["score"] = round(float(np.dot(weights, subs)), 2)
        r["status"] = (
            "观察衰减" if r["decline"] else "研究候选" if r["veto"] else "待独立验证"
        )
        r["grade"] = next(
            g
            for minimum, g in [(90, "S"), (80, "A"), (70, "B"), (60, "C"), (0, "D")]
            if r["score"] >= minimum
        )
    references, chosen = references[:16], chosen[:16]
    m = np.array([[avg(corr(a, b)) for a in references] for b in references])
    return dict(ids=[r["id"] for r in chosen], matrix=m.tolist())


def bounded(values, categories, cap=0.4, group_cap=0.55):
    v = np.maximum(np.asarray(values, float), 1e-9)
    w = np.zeros(len(v))
    groups = np.asarray(categories)
    for _ in range(2 * len(v) + 1):
        remain = 1 - w.sum()
        if remain < 1.0e-9:
            return w
        can = (w < cap - 1e-10) & np.array(
            [w[groups == g].sum() < group_cap - 1e-10 for g in groups]
        )
        if not can.any():
            break
        proposal = v * can
        add = np.minimum(cap - w, remain * proposal / proposal.sum())
        for group in set(categories):
            use = groups == group
            if add[use].sum() > 0:
                add[use] *= min(1, max(0, group_cap - w[use].sum()) / add[use].sum())
        w += add
    raise ValueError("组合不满足单因子或类别权重上限")


def mixture(items, read, active, y, panel, start, h, cfg, path, check):
    chosen = []
    matrix = []
    # Select columns only from the development interval.
    for item in items:
        if item.get("veto") or item.get("decline"):
            continue
        a = read(item) * item["direction"]
        if not np.isfinite(a[START:start][active[START:start]]).all():
            continue
        b = ranks(a) - 0.5
        if any(
            (avg(np.abs(corr(b[START:start], v[START:start]))) or 0) > 0.93
            for v in matrix
        ):
            continue
        if sum(r["category"] == item["category"] for r in chosen) >= 2:
            continue
        chosen.append(item)
        matrix.append(b)
        if len(chosen) == 6:
            break
    if len(chosen) < 3 or len({d["category"] for d in chosen}) < 2:
        return dict(reason="通过筛选且满足相关性与类别上限的独立列不足，未建组合")
    cats = [d["category"] for d in chosen]
    x = np.stack(matrix, axis=-1)
    keys = [d["id"] for d in chosen]
    if cfg["manual"] and set(keys) != set(cfg["manual"]):
        return dict(reason="手选项未全部通过，未建组合")
    periods = []
    n = len(x)
    dates = panel["close"].index
    base = research.replay(panel, {}, start, n - 1, "equal", target=TARGET)
    static = bounded([cfg["manual"].get(k, 1) for k in keys], cats)
    dynamic = np.full_like(y, np.nan)
    pred = np.full_like(y, np.nan)
    prob = pred.copy()
    reduced = {key: pred.copy() for key in keys}
    reduced_prob = {key: pred.copy() for key in keys}
    prior_prob = pred.copy()
    last = static
    for t in range(start, n, 63):
        check("滚动训练与权重更新")
        cut = t - h - 5
        sl = slice(t, min(t + 63, n))
        # Refit only on mature labels with purging and a five-session embargo.
        mask = (
            active[START:cut]
            & np.isfinite(x[START:cut]).all(2)
            & np.isfinite(y[START:cut])
        )
        xx = x[START:cut][mask]
        yy = y[START:cut][mask]
        if len(yy) < 200:
            return dict(reason="成熟训练行不足")
        z = np.column_stack([np.ones(len(xx)), xx])
        w = outcomes.ridge(z, yy, 5.0, np.ones(len(z)))
        logistic = np.array(outcomes.logistic(z, yy))
        pred[sl] = x[sl] @ w[1:] + w[0]
        prob[sl] = outcomes.expit(x[sl] @ logistic[1:] + logistic[0])
        prior_prob[sl] = np.mean(yy > 0)
        # Each challenger is refitted on exactly the same eligible rows and dates.
        for j, key in enumerate(keys):
            zz = np.delete(z, j + 1, axis=1)
            test = np.delete(x[sl], j, axis=2)
            beta = outcomes.ridge(zz, yy, 5.0, np.ones(len(zz)))
            logit = np.asarray(outcomes.logistic(zz, yy))
            reduced[key][sl] = test @ beta[1:] + beta[0]
            reduced_prob[key][sl] = outcomes.expit(test @ logit[1:] + logit[0])
        hist = slice(max(START, cut - 504), cut)
        info = [rank_ic(v[hist], y[hist]) for v in matrix]
        signal = [
            max(0, (avg(r) or 0)) / (np.nanstd(r) + 1e-6) if np.isfinite(r).any() else 0
            for r in info
        ]
        proposal = bounded(signal, cats)
        alpha = min(0.35, 0.1 / max(0.001, np.max(abs(proposal - last))))
        current = last + (proposal - last) * alpha
        dynamic[sl] = x[sl] @ current
        periods.append(
            dict(
                date=str(dates[t].date()),
                last_label=str(dates[cut - 1 + h].date()),
                rows=len(yy),
                weights=current.tolist(),
                ridge=w.tolist(),
                logit=logistic.tolist(),
            )
        )
        last = current
    results = {}
    for name, a in [("fixed", x @ static), ("dynamic", dynamic), ("ai", pred)]:
        check("统一撮合与成本压力测试")
        scores = np.where(active, a, -1e30)
        results[name] = backtest(panel, scores, start, n, base, True)
    use = active[start:-h] & np.isfinite(prob[start:-h]) & np.isfinite(y[start:-h])
    if not use.any():
        return dict(reason="无可评估预测")
    truth = y[start:-h][use] > 0
    probability = prob[start:-h][use]
    loss = np.mean((pred[start:-h][use] - y[start:-h][use]) ** 2)
    prior = prior_prob[start:-h][use]
    ablation, contribution = {}, {}
    full = results["ai"]
    for j, k in enumerate(keys):
        check("逐列剔除重训后回放 · " + chosen[j]["name"])
        lean = reduced[k][start:-h]
        p = reduced_prob[k][start:-h][use]
        book = backtest(panel, np.where(active, reduced[k], -1e30), start, n, base)
        ablation[k] = float(np.mean((lean[use] - y[start:-h][use]) ** 2) - loss)
        net = drawdown = None
        if full and book and full["excess"] is not None and book["excess"] is not None:
            net = full["excess"] - book["excess"]
            drawdown = full["metrics"]["max_drawdown"] - book["metrics"]["max_drawdown"]
        delta = (lean - y[start:-h]) ** 2 - (pred[start:-h] - y[start:-h]) ** 2
        by_day = np.where(
            use.any(1), np.where(use, delta, 0).sum(1) / use.sum(1).clip(1), np.nan
        )
        ci = block_interval(by_day, h)
        contribution[k] = dict(
            stress_passed=bool(full and full["stress_passed"]),
            mse_change=ablation[k],
            interval=ci,
            net_change=net,
            drawdown_change=drawdown,
            accuracy_change=float(
                np.mean((probability >= 0.5) == truth) - np.mean((p >= 0.5) == truth)
            ),
            brier_change=float(
                np.mean((p - truth) ** 2) - np.mean((probability - truth) ** 2)
            ),
            rank_change=avg(
                rank_ic(pred[start:-h], y[start:-h]) - rank_ic(lean, y[start:-h])
            ),
            improved=bool(
                net is not None
                and net > 0
                and drawdown <= 0
                and full["passed"]
                and full["stress_passed"]
                and full["interval"]["low"] > 0
                and ablation[k] > 0
                and ci
                and ci["low"] > 0
            ),
        )
    index = pd.MultiIndex.from_product(
        [dates, panel["close"].columns[:-1]], names=["date", "symbol"]
    )
    frame = pd.DataFrame(x.reshape(-1, len(keys)), index=index, columns=keys)
    frame = frame.loc[active.ravel()]
    predictions = pd.DataFrame(
        dict(expected=pred.ravel(), probability=prob.ravel(), dynamic=dynamic.ravel()),
        index=index,
    )
    artifacts = {}
    raw = pd.DataFrame({item["id"]: read(item).ravel() for item in chosen}, index=index)
    for name, df in [
        ("raw", raw.loc[frame.index]),
        ("features", frame),
        ("labels", pd.DataFrame({"target": y.ravel()}, index=index).loc[frame.index]),
        ("predictions", predictions.loc[frame.index].dropna()),
    ]:
        payload = df.to_parquet()
        atomic(path / (name + ".parquet"), payload)
        artifacts[name] = digest(payload)
    return dict(
        ids=keys,
        names=[d["name"] for d in chosen],
        direction=[d["direction"] for d in chosen],
        fixed=static.tolist(),
        history=periods,
        controls=dict(single=0.4, category=0.55, change=0.1, step=63),
        preprocess="同日成分百分位减 0.5",
        artifacts=artifacts,
        base=base["metrics"],
        results=results,
        n=int(use.sum()),
        accuracy=float(np.mean((probability >= 0.5) == truth)),
        brier=float(np.mean((probability - truth) ** 2)),
        majority=float(np.mean((prior >= 0.5) == truth)),
        baseline_brier=float(np.mean((prior - truth) ** 2)),
        auc=auc(truth, probability),
        mse=float(loss),
        contribution=contribution,
        method="逐折重训剔除 · 同一成熟样本 · 相同交易规则及成本",
        ablation=ablation,
    )


def open_panel(sid, purposes=("factor",)):
    if not re.fullmatch("[0-9a-f]{20}", sid):
        raise ValueError("无效快照编号")
    meta = load(jobs.data_root() / "snapshots" / sid / "manifest.json")
    center_rights.snapshot(meta, *purposes)
    raw, stored = reopen(jobs.data_root(), sid)
    if stored != meta:
        raise ValueError("数据来源已变化")
    if (
        not meta.get("point_in_time")
        or "member" not in raw
        or "available_at" not in raw
    ):
        raise ValueError("FUTURE_DATA_RISK · 缺少逐日成分或可见时点")
    if meta.get("schema") != 2 or len(meta["symbols"]) > 32 or len(raw) > 200000:
        raise ValueError("INCOMPATIBLE_FEED · 仅支持 v2 日线与当前资源预算")
    if (
        str(raw.date.min().date()) != meta["start"]
        or str(raw.date.max().date()) != meta["end"]
        or len(raw) != meta["rows"]
        or sorted(raw.symbol.unique()) != sorted(meta["symbols"])
    ):
        raise ValueError("FUTURE_DATA_RISK · 时间或证券边界与清单不符")
    if raw.available_at.max() > pd.Timestamp(utc()) or trials.protected(
        meta["start"], meta["end"]
    ):
        raise ValueError("FUTURE_DATA_RISK · 尚不可见或正在独立观察")
    data = validate(raw)
    panel = features(data)[0]
    active = validation.eligibility(panel)
    return panel, active, meta


def audit_row(row, raw, y, active, start, h, count, dates):
    # Once selection is locked, append observations without changing direction or score.
    x = raw * row["direction"]
    sample = slice(start, len(x) - h)
    result = stats(x[sample], y[sample], h)
    result["adjusted"] = min(1.0, result["p"] * count)
    result["interval"] = block_interval(rank_ic(x[sample], y[sample]), h)
    result["last_origin"] = str(dates[-h - 1].date())
    result["eligible"] = not row["veto"]
    result["unseen_market"] = False
    row["audit"] = result
    monitor = {}
    for window in [20, 60, 120, 250]:
        w = slice(len(x) - h - window, len(x) - h)
        v = stats(x[w], y[w], h)
        a = groups(x[w], y[w])
        v.update(
            spread=a[-1] - a[0] if a else None,
            coverage=float(np.isfinite(x[w]).sum() / max(1, active[w].sum())),
            sufficient=v["periods"] >= 5,
        )
        monitor[str(window)] = v
    row["monitor"] = monitor
    reasons = []
    if monitor["20"]["coverage"] < 0.9:
        reasons.append("最近成熟窗口覆盖不足")
    if all(
        monitor[k]["sufficient"] and (monitor[k]["rank"] or 0) < 0
        for k in ("60", "120")
    ):
        reasons.append("60 与 120 日窗口方向转负")
    if result["eligible"] and (
        result["adjusted"] >= 0.05 or (result["rank"] or 0) <= 0
    ):
        reasons.append("留出期未确认初筛结论")
    row["alerts"] = reasons
    row["lifecycle"] = (
        "REJECTED" if row["veto"] else "WARNING" if reasons else "CANDIDATE"
    )


def checkpoint(file, identity):
    try:
        data = load(file)
        row = data["row"]
        if (
            data["key"] == identity
            and digest(encode([identity, row]).encode()) == data["sha"]
        ):
            return row
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def run(cfg, path, check):
    began = time.monotonic()
    check("校验快照")
    panel, active, meta = open_panel(cfg["snapshot"], PURPOSES)
    n = len(active)
    if n < 1100:
        raise ValueError("INSUFFICIENT_HISTORY · 研究需至少 1100 个交易日")
    split = int(0.55 * n)
    end = int(0.78 * n)
    h = cfg["horizon"]
    if min(n - end, end - split) <= h + 20 or split - h - 5 - START < 80:
        raise ValueError("INSUFFICIENT_HISTORY · 所选预测周期缺少成熟验证或留出窗口")
    store = Store(jobs.data_root(), panel, active, meta)
    targets = outcomes.horizon_targets(panel, active, HORIZONS)
    labels = {k: np.where(active, v["return"], np.nan) for k, v in targets.items()}
    definitions = cfg["definitions"].copy()
    series = {}
    cost = 0.0

    def read(d):
        nonlocal cost
        if d["id"] not in series:
            start = time.monotonic()
            series[d["id"]] = store.value(d).to_numpy(dtype=float, na_value=np.nan)
            cost += time.monotonic() - start
        return series[d["id"]]

    for i, d in enumerate(definitions):
        if i % 5 == 0:
            check("批量计算 %d / %d" % (i, len(definitions)))
        read(d)
    generations = evolve(cfg, definitions, read, labels[h], active, split, check)
    from .factor_latent import discover

    check("提取训练段自编码器特征")
    started = time.monotonic()
    values, implicit = discover(
        definitions, read, active, split - h - 5, meta, cfg["seed"]
    )
    cost += time.monotonic() - started
    series.update(values)
    definitions.extend(implicit)
    store.finish()
    # factor_studies.attempts stores raw formula budgets. Expand horizons once.
    formulas = (
        cfg["previous_tests"]
        + len(implicit)
        + len(cfg["definitions"])
        + 2 * len(definitions)
        + sum(g["attempts"] for g in generations)
    )
    count = formulas * len(HORIZONS)
    base = research.replay(panel, {}, split, end - 1, "equal", target=TARGET)
    rows = []
    identity = digest(encode([PROTOCOL, cfg, meta, count]).encode())
    for i, d in enumerate(definitions):
        check("验证 %d / %d" % (i + 1, len(definitions)))
        cache = path / "checks" / (d["id"] + ".json")
        key = digest(encode([identity, d]).encode())
        row = checkpoint(cache, key)
        if row is None:
            row = evaluate(
                d, read(d), labels, active, panel, split, end, h, count, base
            )
            variants = sensitivity(d, store, labels[h], split, end, h, row["direction"])
            if variants:
                row["sensitivity"] = variants
                row["robustness"] = sum((v or 0) > 0 for v in variants.values()) / 2
            if d["category"] in ("波动风险", "流动性"):
                metric = "drawdown" if d["category"] == "波动风险" else "volatility"
                sl = slice(split, end - h)
                row["auxiliary"] = dict(
                    role="下行风险" if metric == "drawdown" else "波动风险代理",
                    metric=metric,
                    **stats(
                        read(d)[sl],
                        np.where(active[sl], targets[h][metric][sl], np.nan),
                        h,
                    ),
                )
            row["missing"] = dict(
                outside=int((~active[split:end]).sum()),
                unavailable=int(
                    (active[split:end] & ~np.isfinite(read(d)[split:end])).sum()
                ),
                imputed=0,
            )
            if d["category"] == "市场环境":
                spy = panel["close"][room_context.get().benchmark]
                gross = (spy + panel["dividend"][room_context.get().benchmark]) * panel["split"][room_context.get().benchmark] / spy.shift()
                index = gross.cumprod()
                proxy = pd.DataFrame(read(d), index=spy.index).mean(axis=1)
                row["time_series"] = {}
                for k in HORIZONS:
                    future = (
                        index.shift(-k)
                        / index.shift(-1)
                        * spy.shift(-1)
                        / panel["open"][room_context.get().benchmark].shift(-1)
                        - 1
                    )
                    sample = slice(split, end - k)
                    rho = proxy.iloc[sample].corr(future.iloc[sample])
                    row["time_series"][str(k)] = (
                        float(rho) if np.isfinite(rho) else None
                    )
            save(cache, dict(key=key, row=row, sha=digest(encode([key, row]).encode())))
        rows.append(row)
    check("独立性与衰减")
    corr_matrix = screen(rows, read, split, end, h, cfg["weights"], count)
    rows.sort(key=lambda d: (len(d["veto"]), -d["score"]))
    subset = [
        r
        for r in rows
        if not r["veto"]
        and not r["decline"]
        and r["days"]
        and r["initial"] is not None
        and r["coverage"] >= 0.98
        and (not cfg["manual"] or r["id"] in cfg["manual"])
    ]
    if cfg["manual"] and {r["id"] for r in subset} != set(cfg["manual"]):
        combo = dict(
            reason="手选项未全部通过筛选，未建组合",
            rejected=sorted(set(cfg["manual"]) - {r["id"] for r in subset}),
        )
    else:
        combo = mixture(
            subset, read, active, labels[h], panel, end, h, cfg, path, check
        )
    idx = panel["close"].index
    for i, row in enumerate(rows):
        if not i % 10:
            check("留出评估与衰减监测 %d / %d" % (i + 1, len(rows)))
        audit_row(row, read(row), labels[h], active, end, h, count, idx)
    from .factor_forward import prepare

    prospective = prepare(meta, rows, read, h, active[-1])
    for row in rows:
        if row["id"] in prospective.get("scores", {}):
            row["lifecycle"] = "OBSERVING"
    history = market_history(jobs.data_root(), meta["end"])
    check("保存研究证据")
    return dict(
        protocol=PROTOCOL,
        engine=ENGINE,
        meta=meta,
        created=utc(),
        axis=list(panel["close"].columns[:-1]),
        validation_start=str(idx[split].date()),
        audit_start=str(idx[end].date()),
        audit=dict(
            train_last_label=str(idx[split - 6].date()),
            embargo=5,
            screen_last_label=str(idx[end - 1].date()),
            frozen=[r["id"] for r in subset],
            historical_only=True,
            alerts=sum(bool(r["alerts"]) for r in rows),
            pending_labels=int(active[-h:].sum()),
            verified_receipt=bool(prospective.get("receipt")),
        ),
        prospective=prospective,
        horizon=h,
        search=generations,
        latent=len(implicit),
        total=len(rows),
        created_count=len(rows) - len(cfg["definitions"]),
        tested=count,
        trial_units=dict(
            formula_budget=formulas,
            horizons=len(HORIZONS),
            historical_formula_budget=cfg["previous_tests"],
        ),
        passed=sum(not r["veto"] for r in rows),
        effective=0,
        formal=0,
        veto=["历史数据非独立终检", "缺少独立模拟观察与审批", "未核验全部实际交易成本"],
        history=history,
        definitions=rows,
        correlation=corr_matrix,
        combo=combo,
        cells=sum(int(np.isfinite(v).sum()) for v in series.values()),
        seconds=time.monotonic() - began,
        calculation=cost,
        hits=store.hits,
        incremental=store.incremental,
        live_trading=False,
    )


def defaults(sid):
    return dict(
        snapshot=sid,
        seed=311,
        horizon=20,
        previous_tests=0,
        windows=[5, 10, 20, 60, 120],
        fields=["tr", "ret", "volume", "amount", "range_pct", "gap"],
        operators=["cross", "corr", "z", "reverse", "smooth", "change"],
        population=8,
        generations=2,
        manual={},
        weights=list(SCORE),
        definitions=presets(),
    )
