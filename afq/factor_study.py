"""Development-only factor trials. Search, screening and a chronological audit are disjoint.
No experimental score can enter the registry or paper ledger.
"""

import random
import time

import numpy as np
import pandas as pd
from scipy.stats import ttest_1samp

from . import jobs, outcomes, research, trials, validation
from .data import atomic, digest, features, load, reopen, save, utc, validate
from .factor_engine import ENGINE, HORIZONS, Store, define, presets
from .policy import TARGET

SCORE = (25, 15, 20, 10, 10, 10, 5, 5)
START = 255


def avg(x):
    x = np.asarray(x)
    x = x[np.isfinite(x)]
    return float(x.mean()) if len(x) else None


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


def groups(x, y, k=5):
    good = np.isfinite(x) & np.isfinite(y)
    order = ranks(np.where(good, x, np.nan))
    eligible = (good.sum(1) >= k) & (
        np.nan_to_num(order, nan=0).max(1) > np.where(good, order, 1).min(1)
    )
    bins = np.ceil(order * k - 1e-10)
    returns = []
    for i in range(1, k + 1):
        use = (bins == i) & eligible[:, None]
        count = use.sum(1)
        returns.append(
            np.where(count, np.where(use, y, 0.0).sum(1) / count.clip(1), np.nan)
        )
    a = np.array(returns).T
    a = a[np.isfinite(a).all(1)]
    return [] if not len(a) else a.mean(0).tolist()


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
            except ValueError:
                continue
            if d["id"] in known or d["window"] > 252:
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
                parents=[k[1]["id"] for k in top],
                best=max(x for x, d in pool),
            )
        )
    return log


def market_history(root):
    file = root / "history" / "latest.json"
    if not file.exists():
        return None
    m = load(file)
    path = file.parent / m["snapshot"] / "SPX.csv"
    if not path.is_file() or digest(path.read_bytes()) != m["checksums"]["SPX.csv"]:
        return None
    frame = pd.read_csv(path)
    x = frame.close.pct_change(250)
    y = frame.close.shift(-20) / frame.close - 1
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
            costs={k: t["excess"] for k, t in grid.items()},
            stress={k: t["passed"] for k, t in stress.items()},
            interval=research.bootstrap(run["nav"], base["nav"]),
            decisions=run["decisions"],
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
    trend = panel["close"].SPY.pct_change(60).iloc[valid]
    regimes = {
        label: avg(r[mask])
        for label, mask in [
            ("上涨", trend > 0.05),
            ("下跌", trend < -0.05),
            ("震荡", trend.abs() <= 0.05),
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
    if adjusted >= 0.05:
        reasons.append("多重校正未通过")
    # Nonmembers receive a non-tradable sentinel only at the replay boundary.
    book = None
    if initial is not None and s["days"]:
        book = backtest(panel, np.where(active, x, -1e30), split, stop, base)
    if not book or not book["passed"]:
        reasons.append("成本或回撤未通过")
    group = groups(x[valid], y[valid])
    return dict(
        **d,
        initial=initial,
        direction=direction,
        coverage=coverage,
        **s,
        decay=decay,
        blocks=blocks,
        groups=group,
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


def screen(rows, read, split, stop, h, weights):
    # No final audit data in duplicate detection, scoring, direction or selection.
    chosen = []
    references = []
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
        coeff = [avg(corr(a, b)) or 0 for b in references]
        maximum = max(map(abs, coeff), default=0.0)
        if maximum >= 0.95:
            r["duplicate"] = chosen[int(np.argmax(np.abs(coeff)))]["name"]
            r["veto"].append("高度相关")
        elif len(chosen) < 16 and r["days"] and r["coverage"] >= 0.95:
            references.append(a)
            chosen.append(r)
        book = r["backtest"]
        subs = [
            np.clip((r["rank"] or 0) * 10, 0, 1),
            r["stability"],
            int(bool(book and book["passed"])),
            max(0, 1 - book["metrics"]["max_drawdown"] / 0.25) if book else 0,
            1 - maximum,
            np.mean([(v or 0) > 0 for v in r["regimes"].values()]),
            r["coverage"],
            1 / (1 + len(r["expr"]) / 80),
        ]
        r["score"] = round(float(np.dot(weights, subs)), 2)
        r["status"] = (
            "观察衰减" if r["decline"] else "研究候选" if r["veto"] else "待独立验证"
        )
        r["grade"] = "F" if not r["days"] or r["coverage"] < 0.9 else None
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
        a = read(item) * item["direction"]
        if not np.isfinite(a[START:start][active[START:start]]).all():
            continue
        b = ranks(a) - 0.5
        if any(
            abs(avg(corr(b[START:start], v[START:start])) or 0) > 0.93 for v in matrix
        ):
            continue
        if sum(r["category"] == item["category"] for r in chosen) >= 2:
            continue
        chosen.append(item)
        matrix.append(b)
        if len(chosen) == 6:
            break
    if len(chosen) < 3 or len({d["category"] for d in chosen}) < 2:
        return dict(reason="独立可用列不足")
    cats = [d["category"] for d in chosen]
    x = np.stack(matrix, axis=-1)
    keys = [d["id"] for d in chosen]
    periods = []
    n = len(x)
    dates = panel["close"].index
    base = research.replay(panel, {}, start, n - 1, "equal", target=TARGET)
    static = bounded([cfg["manual"].get(k, 1) for k in keys], cats)
    dynamic = np.full_like(y, np.nan)
    pred = np.full_like(y, np.nan)
    prob = pred.copy()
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
    # Ablation holds trained coefficients fixed and removes one contribution.
    loss = np.mean((pred[start:-h][use] - y[start:-h][use]) ** 2)
    ablation = {}
    for j, k in enumerate(keys):
        reduced = pred.copy()
        for t, row in zip(range(start, n, 63), periods):
            reduced[t : t + 63] -= x[t : t + 63, :, j] * row["ridge"][j + 1]
        ablation[k] = float(
            np.mean((reduced[start:-h][use] - y[start:-h][use]) ** 2) - loss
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
    for name, df in [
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
        majority=float(max(truth.mean(), 1 - truth.mean())),
        ablation=ablation,
    )


def open_panel(sid):
    raw, meta = reopen(jobs.ROOT, sid)
    if (
        not meta.get("point_in_time")
        or "member" not in raw
        or "available_at" not in raw
    ):
        raise ValueError("FUTURE_DATA_RISK · 缺少逐日成分或可见时点")
    if meta.get("schema") != 2 or len(meta["symbols"]) > 32 or len(raw) > 200000:
        raise ValueError("INCOMPATIBLE_FEED · 仅支持 v2 日线与当前资源预算")
    if raw.available_at.max() > pd.Timestamp(utc()) or trials.protected(
        meta["start"], meta["end"]
    ):
        raise ValueError("FUTURE_DATA_RISK · 尚不可见或正在独立观察")
    data = validate(raw)
    panel = features(data)[0]
    active = validation.eligibility(panel)
    return panel, active, meta


def run(cfg, path, check):
    began = time.monotonic()
    check("校验快照")
    panel, active, meta = open_panel(cfg["snapshot"])
    n = len(active)
    if n < 1100:
        raise ValueError("INSUFFICIENT_HISTORY · 研究需至少 1100 个交易日")
    split = int(0.55 * n)
    end = int(0.78 * n)
    h = cfg["horizon"]
    store = Store(jobs.ROOT, panel, active, meta)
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
    count = (
        cfg["previous_tests"]
        + len(implicit)
        + len(cfg["definitions"])
        + sum(g["attempts"] for g in generations)
    ) * len(HORIZONS)
    base = research.replay(panel, {}, split, end - 1, "equal", target=TARGET)
    rows = []
    for i, d in enumerate(definitions):
        check("验证 %d / %d" % (i + 1, len(definitions)))
        cache = path / "checks" / (d["id"] + ".json")
        if cache.is_file():
            row = load(cache)
        else:
            row = evaluate(
                d, read(d), labels, active, panel, split, end, h, count, base
            )
            if d["category"] == "市场环境":
                spy = panel["close"].SPY
                gross = (spy + panel["dividend"].SPY) * panel["split"].SPY / spy.shift()
                index = gross.cumprod()
                proxy = pd.DataFrame(read(d), index=spy.index).mean(axis=1)
                row["time_series"] = {}
                for k in HORIZONS:
                    future = (
                        index.shift(-k)
                        / index.shift(-1)
                        * spy.shift(-1)
                        / panel["open"].SPY.shift(-1)
                        - 1
                    )
                    sample = slice(split, end - k)
                    rho = proxy.iloc[sample].corr(future.iloc[sample])
                    row["time_series"][str(k)] = (
                        float(rho) if np.isfinite(rho) else None
                    )
            save(cache, row)
        rows.append(row)
    check("独立性与衰减")
    corr_matrix = screen(rows, read, split, end, h, cfg["weights"])
    rows.sort(key=lambda d: (len(d["veto"]), -d["score"]))
    subset = [
        r
        for r in rows
        if r["days"]
        and r["initial"] is not None
        and r["coverage"] >= 0.98
        and (not cfg["manual"] or r["id"] in cfg["manual"])
    ]
    combo = mixture(subset, read, active, labels[h], panel, end, h, cfg, path, check)
    if cfg["manual"] and set(combo.get("ids", [])) != set(cfg["manual"]):
        raise ValueError("组合存在缺失、不可用、过度相关或同类集中的因子，请重选")
    idx = panel["close"].index
    history = market_history(jobs.ROOT)
    check("保存研究证据")
    return dict(
        engine=ENGINE,
        meta=meta,
        created=utc(),
        axis=list(panel["close"].columns[:-1]),
        validation_start=str(idx[split].date()),
        audit_start=str(idx[end].date()),
        horizon=h,
        search=generations,
        latent=len(implicit),
        total=len(rows),
        created_count=len(rows) - len(cfg["definitions"]),
        tested=count,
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
