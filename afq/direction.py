"""Frozen exploratory loss ablations. No job, registry, account, or holdout writes."""

from __future__ import annotations

import argparse
from pathlib import Path
import platform
import time

import numpy as np
import pandas as pd
from scipy.special import expit
import torch
from torch import nn
from torch.nn import functional as F

from . import competition, dynamic_data, dynamic_ledger, jobs, trials
from .data import HORIZON, WINDOW, digest, features, load, reopen, save, utc
from .history import checksum
from .models import Tiny, losses, windows
from .outcomes import horizon_targets

SPEC_HASH = "d6faaae5909f4d336cca5889344290960f988736122ec543283bc31bb75eb651"
SEED = 42


def register(directory: Path, source: Path):
    content = source.read_bytes().replace(b"\r\n", b"\n")
    if digest(content) != SPEC_HASH:
        raise ValueError("预登记协议摘要不符")
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "protocol.json").write_bytes(content)
    save(directory / "registration.json", dict(registered=utc(), sha256=SPEC_HASH))


def protocol(directory: Path):
    marker = load(directory / "registration.json")
    if (
        marker["sha256"] != SPEC_HASH
        or checksum(directory / "protocol.json") != SPEC_HASH
    ):
        raise ValueError("冻结方案被更改")
    spec = load(directory / "protocol.json")
    jobs.check_mode()
    if trials.protected(spec["dates"][0], spec["dates"][-1]):
        raise ValueError("不得使用受保护的前瞻区间")
    return spec


def train_dates(start):
    return np.arange(start - HORIZON - 6, 178, -HORIZON)[::-1]


def proxy_groups(p, valid, fund, length=126):
    """Assign by trailing residual correlation, never by future stock returns."""
    if (
        not p.dates.equals(fund.index)
        or not np.isfinite(fund).all().all()
        or (fund <= 0).any().any()
    ):
        raise ValueError("行业代理日期与价格不完整")
    etf = fund.pct_change(fill_method=None)
    excess = etf.iloc[:, 1:].sub(etf.SPY, axis=0)
    r = np.full(p.close.shape, np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        r[1:] = (p.close[1:] + p.dividend[1:]) * p.split[1:] / p.close[:-1] - 1
    r[1:][~(valid[1:] & valid[:-1])] = np.nan
    r -= etf.SPY.to_numpy()[:, None]
    group = np.full(r.shape, -1, dtype=np.int16)
    e = excess.to_numpy()
    for i in range(length, len(r)):
        z = r[i - length + 1 : i + 1]
        ok = np.isfinite(z).all(0)
        a = z[:, ok]
        b = e[i - length + 1 : i + 1]
        a = a - a.mean(0)
        b = b - b.mean(0)
        sc = np.linalg.norm(a, axis=0)[:, None] * np.linalg.norm(b, axis=0)
        if not (sc > 0).all():
            sc = np.where(sc > 0, sc, np.inf)
        corr = a.T @ b / sc
        corr[~np.isfinite(sc)] = -np.inf
        group[i, ok] = np.where(np.isfinite(corr).any(1), corr.argmax(1), -1)
    return group


def neutral(x, y, active, groups, minimum=5):
    """Fix membership at D0. A missing future outcome censors the entire group's labels only."""
    out_x = np.full_like(x, np.nan)
    out_y = np.full_like(y, np.nan)
    use = np.zeros_like(active)
    for i in range(len(active)):
        for g in np.unique(groups[i, active[i]]):
            if g < 0:
                continue
            idx = np.flatnonzero(active[i] & (groups[i] == g))
            if len(idx) < minimum:
                continue
            use[i, idx] = True
            a = x[i, idx].astype(float)
            out_x[i, idx] = a - a.mean(0)
            target = y[i, idx]
            if np.isfinite(target).all():
                out_y[i, idx] = target - target.mean()
    return out_x, out_y, use


def source(spec):
    root = jobs.data_root()
    meta = load(root / "history" / spec["archive"] / "manifest.json")
    p = dynamic_data.archive(root, meta)
    last = p.dates.get_loc(spec["dates"][-1]) + 1
    # Limit the research view before computing returns, warm-up or membership ranks.
    for k, values in vars(p).items():
        if k != "symbols":
            setattr(p, k, values[:last].copy())
    if len(p.dates) - p.dates.get_loc(spec["dates"][1]) != 756:
        raise ValueError("冻结日历不符")
    m = dynamic_data.samples(p)
    daily = root / "raw" / "history" / meta["raw_cache"] / "daily_prices.parquet"
    if checksum(daily) != spec["etf_sha256"]:
        raise ValueError("行业代理摘要不符")
    fund = pd.read_parquet(daily, columns=["SPY", *spec["etfs"]]).reindex(p.dates)
    raw, details = reopen(root, spec["spy"])
    if details["sha256"] != spec["spy_sha256"]:
        raise ValueError("市场基准摘要不符")
    panel, names, x, y = features(raw.loc[pd.to_datetime(raw.date).isin(p.dates)])
    if not panel["close"].index.equals(p.dates) or panel["close"].columns[-1] != "SPY":
        raise ValueError("基准日期或顺序不一致")
    members = panel["member"].to_numpy(bool)[:, :-1]
    targets = horizon_targets(panel, members)[HORIZON]
    spy = (targets["return"] - targets["excess"])[:, :1]
    if not np.isfinite(spy[:-HORIZON]).all():
        raise ValueError("市场基准标签缺失")
    return p, m, fund, spy, (x, y, members, names, list(panel["close"].columns[:-1]))


def encode(x, ix, valid, sequential=False):
    """Flatten each day's eligible rows, keeping offsets for equal date weights."""
    i, j = np.nonzero(valid[ix])
    if not len(i):
        raise ValueError("无有效样本")
    rows = windows(x)[ix[i] - WINDOW + 1, j] if sequential else x[ix[i], j]
    if not np.isfinite(rows).all():
        raise ValueError("特征缺失")
    return rows, i, j


def build_model(width, sequential):
    torch.manual_seed(SEED)
    if sequential:
        return Tiny(width)
    return nn.Sequential(nn.Linear(width, 32), nn.Tanh(), nn.Linear(32, 4))


def class_weights(y, counts):
    by_row = np.repeat(counts, counts)
    if len(y) != len(by_row) or not len(y) or not np.isfinite(y).all():
        raise ValueError("按日类别计数不符")
    rate = np.average(y > 0, weights=1.0 / by_row)
    if not 0 < rate < 1:
        raise ValueError("训练期只有单一类别")
    return np.where(y > 0, 0.5 / rate, 0.5 / (1 - rate))


def neural(z, y, counts, multi, sequential, *, balanced=False):
    model = build_model(z.shape[-1], sequential)
    opt = torch.optim.Adam(model.parameters(), lr=0.003)
    rng = np.random.default_rng(SEED)
    parts = np.r_[0, counts.cumsum()]
    a = torch.as_tensor(z, dtype=torch.float32)
    b = torch.as_tensor(y, dtype=torch.float32)
    weights = (
        torch.as_tensor(class_weights(y, counts), dtype=b.dtype) if balanced else None
    )
    history = []
    for _ in range(5):
        days = rng.permutation(np.flatnonzero(counts))
        costs = []
        for start in range(0, len(days), 8):
            batch = days[start : start + 8]
            spans = [slice(parts[i], parts[i + 1]) for i in batch]
            values = model(torch.cat([a[s] for s in spans]))
            terms = []
            for pred, s in zip(
                torch.split(values, counts[batch].tolist()), spans, strict=True
            ):
                target = b[s]
                if multi:
                    loss = losses(pred[None], target[None]).mean()
                else:
                    loss = F.binary_cross_entropy_with_logits(
                        pred[:, 0],
                        (target > 0).float(),
                        weight=weights[s] if balanced else None,
                    )
                terms.append(loss)
            obj = torch.stack(terms).mean()
            if not torch.isfinite(obj):
                raise ValueError("损失非有限")
            opt.zero_grad()
            obj.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
            opt.step()
            costs.extend([float(item.detach()) for item in terms])
        history.append(float(np.mean(costs)))
    return model, history


def logit(z, y, count, row):
    from scipy.optimize import minimize

    w = 1.0 / count[row]
    w /= w.sum()
    design = np.column_stack([np.ones(len(z)), z]).astype(float)
    up = (y > 0).astype(float)

    def loss(beta):
        score = design @ beta
        penalty = beta.copy()
        penalty[0] = 0
        return w @ (np.logaddexp(0, score) - up * score) + 0.005 * (
            penalty @ penalty
        ), design.T @ ((expit(score) - up) * w) + 0.01 * penalty

    result = minimize(loss, np.zeros(design.shape[1]), method="L-BFGS-B", jac=True)
    if not result.success:
        raise ValueError("Logistic 未收敛")
    return result.x


def infer(path, matrix, method, sequential):
    card = load(path / "fit.json")
    z = ((matrix - card["mean"]) / card["sd"]).clip(-8, 8)
    if method == "logistic":
        beta = np.array(card["beta"])
        return expit(z @ beta[1:] + beta[0])
    model = build_model(z.shape[-1], sequential)
    model.load_state_dict(
        torch.load(path / "weights.pt", weights_only=True, map_location="cpu")
    )
    model.eval()
    with torch.no_grad():
        a = torch.as_tensor(z, dtype=torch.float32)
        return torch.cat(
            [model(batch)[:, 0].sigmoid() for batch in a.split(2048)]
        ).numpy()


def score(prob, target, active):
    use = active & np.isfinite(target)
    if not use.any() or not np.isfinite(prob[active]).all():
        raise ValueError("预测无效")
    result = competition.evaluate(prob, np.zeros_like(prob), prob, target, use)
    result = {
        k: result[k]
        for k in (
            "count",
            "up_share",
            "predicted_up_share",
            "accuracy",
            "balanced_accuracy",
            "mcc",
            "auc",
            "brier",
            "logloss",
            "rank_ic",
            "ece",
            "degenerate",
            "reasons",
        )
    }
    majority = max(result["up_share"], 1 - result["up_share"])
    result.update(
        predictions=int(active.sum()),
        majority=majority,
        passed=bool(
            not result["degenerate"]
            and result["count"] >= 100
            and (result["auc"] or 0) > 0.5
            and result["mcc"] > 0
            and result["accuracy"] > majority
        ),
    )
    return result


def fit_variant(
    directory, method, x, y, valid, dates, symbols, features_, sequential, verify
):
    n = len(dates)
    first = n - 756
    pred = np.full_like(y, np.nan, dtype=float)
    diagnostics = []
    for start in range(first, n, 252):
        fold = directory / str(start)
        train, test = train_dates(start), np.arange(start, start + 252)
        if not verify:
            fold.mkdir(parents=True)
            a, u, v = encode(x, train, valid & np.isfinite(y), sequential)
            observations = y[train[u], v]
            flat = a.reshape(-1, a.shape[-1]).astype(float)
            mean, sd = flat.mean(0), flat.std(0).clip(min=1e-8)
            z = ((a - mean) / sd).clip(-8, 8)
            counts = np.bincount(u, minlength=len(train))
            card = dict(
                mean=mean.tolist(),
                sd=sd.tolist(),
                dates=dates[train].strftime("%Y-%m-%d").tolist(),
                features=features_,
                samples=len(u),
                train_counts=counts.tolist(),
                last_label=str(dates[train[-1] + 20].date()),
                test_start=str(dates[start].date()),
                test_end=str(dates[start + 251].date()),
                up_share=float((observations > 0).mean()),
            )
            if method == "logistic":
                card["beta"] = logit(z, observations, counts, u).tolist()
            else:
                model, card["losses"] = neural(
                    z,
                    observations,
                    counts,
                    method == "multi",
                    sequential,
                    balanced=method == "balanced",
                )
                torch.save(model.state_dict(), fold / "weights.pt")
            save(fold / "fit.json", card)
        b, row, col = encode(x, test, valid, sequential)
        pred[test[row], col] = infer(fold, b, method, sequential)
        ix = slice(start, start + 252 - HORIZON)
        diagnostics.append(score(pred[ix], y[ix], valid[ix]))
    mature = slice(first, n - HORIZON)
    sparse = slice(first, n - HORIZON, HORIZON)
    main = score(pred[mature], y[mature], valid[mature])
    main["folds"] = diagnostics
    main["spaced"] = score(pred[sparse], y[sparse], valid[sparse])
    main["passes_all_folds"] = all(d["passed"] for d in diagnostics) and main["passed"]
    i, j = np.nonzero(valid[first:])
    i += first
    rows = pd.DataFrame(
        dict(
            date=dates[i],
            ticker=np.array(symbols)[j],
            probability=pred[i, j],
            outcome=y[i, j],
        )
    )
    dest = directory / "predictions.parquet"
    if verify:
        pd.testing.assert_frame_equal(rows, pd.read_parquet(dest), check_exact=True)
    else:
        rows.to_parquet(dest, index=False)
    return pred, main


def inventory(out):
    files = {}
    for file in sorted(out.rglob("*")):
        if not file.resolve().is_relative_to(out.resolve()):
            raise ValueError("证据目录越界")
        if file.is_file():
            files[file.relative_to(out).as_posix()] = checksum(file)
    return files


def verify_files(out):
    actual = inventory(out)
    if "summary.json" not in actual or load(out.parent / "checksums.json") != actual:
        raise ValueError("研究证据不一致")


def run(folder, verify=False):
    spec = protocol(folder)
    out = folder / "results"
    torch.set_num_threads(2)
    if verify:
        verify_files(out)
    else:
        out.mkdir(exist_ok=False)
        save(
            out / "runtime.json",
            dict(
                start=utc(),
                protocol_sha256=SPEC_HASH,
                python=platform.python_version(),
                torch=torch.__version__,
                pandas=pd.__version__,
                numpy=np.__version__,
                source={
                    k.name: checksum(k)
                    for k in sorted(Path(__file__).parent.glob("*.py"))
                },
            ),
        )
    p, m, fund, spy, fixed = source(spec)
    print("source", len(p.dates), len(p.symbols), flush=True)
    assigned = proxy_groups(p, m.valid, fund)
    active = m.pool()
    xs, ys, sector = neutral(m.x, m.y, active, assigned)
    groups = dict(
        absolute=(m.x, m.y, active),
        excess_spy=(m.x, m.y - spy, active),
        sector_proxy=(xs, ys, sector),
        tcn12=fixed[:3],
    )
    variants = {}
    size = active[-756:].sum(1)
    for task, (x, y, use) in groups.items():
        sequential = task == "tcn12"
        labels = np.where(np.abs(y) <= 1e-12, 0.0, y)
        names, axis = (
            fixed[3:] if sequential else (list(dynamic_data.FEATURES), p.symbols)
        )
        if not sequential and task != "excess_spy":
            book = dynamic_ledger.replay(p, m, len(p.dates) - 756, len(p.dates), use)
            file = out / (task + "-equal.json")
            if verify:
                if load(file) != book:
                    raise ValueError("基准复核失败")
            else:
                save(file, book)
        for method in (
            ("single", "multi") if sequential else ("logistic", "single", "multi")
        ):
            label = task + "-" + method
            directory = out / label
            probs, results = fit_variant(
                directory,
                method,
                x,
                labels,
                use,
                p.dates,
                axis,
                names,
                sequential,
                verify,
            )
            if not sequential:
                book = dynamic_ledger.replay(
                    p, m, len(p.dates) - 756, len(p.dates), use, probs
                )
                file = directory / "ledger.json"
                if verify:
                    if load(file) != book:
                        raise ValueError("回放复核失败")
                else:
                    save(file, book)
                results["ledger"] = {
                    k: book[k]
                    for k in (
                        "net_return",
                        "max_drawdown",
                        "frozen",
                        "trades",
                        "blocked",
                        "complete",
                    )
                }
            variants[label] = results
            print(
                label,
                results["count"],
                results["auc"],
                results["passes_all_folds"],
                flush=True,
            )
    report = dict(
        protocol=spec["protocol"],
        sha256=SPEC_HASH,
        dates=spec["dates"],
        historical_independent=False,
        admitted=False,
        minimum=int(size.min()),
        maximum=int(size.max()),
        variants=variants,
    )
    if verify:
        if report != load(out / "summary.json"):
            raise ValueError("指标复核失败")
    else:
        save(out / "summary.json", report)
        save(folder / "checksums.json", inventory(out))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--register", type=Path)
    mode.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    if args.register:
        register(args.directory, args.register)
    else:
        before = time.monotonic()
        run(args.directory, args.verify)
        print("verified" if args.verify else "finished", time.monotonic() - before)
