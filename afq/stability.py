"""Read-only research on point-in-time constituents. Never a promotion channel."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import platform
import time

import numpy as np
import pandas as pd
from scipy.optimize import minimize_scalar
from scipy.special import log_softmax, softmax
from scipy.stats import rankdata
import torch
from torch import nn
from torch.nn import functional as F

from . import dynamic, dynamic_data, dynamic_ledger, jobs, trials, native_resources
from .data import HORIZON, digest, load, save, utc
from .history import checksum

EXTRA = [
    "momentum_percentile",
    "volatility_percentile",
    "breadth",
    "relative_return_20",
    "observed",
]
SPEC = dict(
    version="pit-stability-1",
    archive="90aebdc6efb550d21a4a",
    start="2015-01-02",
    end="2026-12-23",
    horizon=HORIZON,
    band_bp=12,
    window=20,
    features=[*dynamic_data.FEATURES, *EXTRA],
    universe="all warm point-in-time members, no forward filter",
    seeds=[17, 42, 73],
    epochs=3,
    batch=512,
    lr=0.001,
    layers=[1, 2, 4, 8],
    channels=32,
    drop=0.15,
    loss="sqrt inverse frequency CE + 0.5 Huber",
    prior_correction="divide by class weight before temperature calibration",
    selection="equal seed mean, no winner selection",
    return_scale=0.10,
    training_stride=20,
    calibration=126,
    embargo=5,
    folds=[252, 252, 252, 126],
    calibration_bounds=[0.5, 4.0],
    threshold=0.5,
    ranking="mean predicted return",
    historical_independent=False,
    promotion_allowed=False,
)
BASELINE = "linear"
PRIMARY = "mean"
SEEDS = [f"seed_{s}" for s in SPEC["seeds"]]
METHODS = [BASELINE, *SEEDS, PRIMARY]


def buckets(y):
    # Splitting the neutral band at zero gives coherent binary and three-class odds.
    b = SPEC["band_bp"] / 10000
    if not np.isfinite(y).all():
        raise ValueError("训练标签未到期")
    return (y >= -b).astype(np.int64) + (y > 0) + (y > b)


def three(prob):
    return np.stack([prob[..., 0], prob[..., 1] + prob[..., 2], prob[..., 3]], axis=-1)


def indices(start):
    gap = HORIZON + SPEC["embargo"]
    calibration = np.arange(start - gap - SPEC["calibration"], start - gap)
    train = np.arange(calibration[0] - gap - 1, 178, -SPEC["training_stride"])[::-1]
    if not len(train):
        raise ValueError("训练窗口不足")
    return train, calibration


def features(m, active):
    """Compute market breadth, demeaned returns and ranks using D0 information only."""
    sequence = np.full((*active.shape, len(SPEC["features"])), np.nan, dtype=np.float32)
    sequence[..., :8] = m.x
    count = active.sum(1, keepdims=True).clip(min=1)
    for offset, idx in enumerate((1, 3)):
        col = np.where(active, m.x[:, :, idx], np.nan)
        sequence[:, :, 8 + offset] = (
            rankdata(col, axis=1, nan_policy="omit") - 0.5
        ) / count
    ret = np.where(active, m.x[:, :, 1], 0)
    sequence[:, :, 10] = (ret > 0).sum(axis=1, keepdims=True) / count
    sequence[:, :, 11] = ret - ret.sum(axis=1, keepdims=True) / count
    sequence[:, :, 12] = active
    sequence[~active] = np.nan
    if not np.isfinite(sequence[active]).all():
        raise ValueError("成分特征缺失")
    return sequence


def rows(active, days, y=None):
    # Future labels may only affect the training/calibration loss, never stock selection.
    use = active[days]
    if y is not None:
        use = use & np.isfinite(y[days])
    i, j = np.nonzero(use)
    return days[i], j


def sequences(x, positions, mu, sd):
    day, symbol = positions
    if not len(day) or day.min() < SPEC["window"] - 1:
        raise ValueError("缺少历史输入")
    times = day[:, None] + np.arange(1 - SPEC["window"], 1)
    vals = x[times, symbol[:, None]]
    z = np.clip((vals - mu) / sd, -8, 8)
    z[..., -1] = vals[..., -1]
    # A missing or pre-membership date is masked, not reconstructed from future prices.
    return np.nan_to_num(z, nan=0.0).astype("float32", copy=False)


class Temporal(nn.Module):
    def __init__(self):
        super().__init__()
        width = len(SPEC["features"])
        layers = []
        for dilation in SPEC["layers"]:
            layers.extend(
                [
                    nn.ConstantPad1d((2 * dilation, 0), 0),
                    nn.Conv1d(width, SPEC["channels"], 3, dilation=dilation),
                    nn.ReLU(),
                    nn.Dropout(SPEC["drop"]),
                ]
            )
            width = SPEC["channels"]
        self.body = nn.Sequential(*layers)
        self.head = nn.Linear(width, 5)

    def forward(self, x):
        return self.head(self.body(x.transpose(1, 2))[:, :, -1])


def train_model(features_, returns, seed, weight, check):
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    model = Temporal().cuda()
    x = torch.from_numpy(features_).cuda()
    c = torch.from_numpy(buckets(returns)).cuda()
    y = torch.as_tensor(
        returns / SPEC["return_scale"], device="cuda", dtype=torch.float32
    )
    weights = torch.as_tensor(weight, device="cuda", dtype=torch.float32)
    opt = torch.optim.AdamW(model.parameters(), lr=SPEC["lr"], weight_decay=0.0001)
    scaler = torch.amp.GradScaler("cuda", init_scale=1024)
    epoch_losses = []
    for _ in range(SPEC["epochs"]):
        order = rng.permutation(len(x))
        total = 0.0
        for start in range(0, len(x), SPEC["batch"]):
            check()
            idx = torch.from_numpy(order[start : start + SPEC["batch"]]).cuda()
            opt.zero_grad(set_to_none=True)
            with torch.autocast("cuda"):
                output = model(x[idx])
                cost = F.cross_entropy(
                    output[:, :4], c[idx], weight=weights
                ) + 0.5 * F.huber_loss(output[:, 4], y[idx])
            scaler.scale(cost).backward()
            scaler.unscale_(opt)
            nn.utils.clip_grad_norm_(model.parameters(), 3, error_if_nonfinite=True)
            scaler.step(opt)
            scaler.update()
            total += float(cost.detach()) * len(idx)
        epoch_losses.append(total / len(x))
    return model.eval(), epoch_losses


@torch.inference_mode()
def predict(model, x, positions, mu, sd, weight, check):
    i, j = positions
    result = np.empty((len(i), 5), dtype=float)
    for start in range(0, len(i), SPEC["batch"]):
        check()
        part = slice(start, start + SPEC["batch"])
        batch = sequences(x, (i[part], j[part]), mu, sd)
        result[part] = model(torch.from_numpy(batch).cuda()).cpu().numpy()
    result[:, :4] -= np.log(weight)
    result[:, 4] *= SPEC["return_scale"]
    if not np.isfinite(result).all():
        raise ValueError("非有限预测")
    return result


def temperature(scores, labels):
    def loss(t):
        return float(
            -log_softmax(scores / t, axis=1)[np.arange(len(labels)), labels].mean()
        )

    if np.bincount(labels, minlength=4).min() < 10:
        return dict(value=1.0, raw=loss(1), calibrated=loss(1), fitted=False)
    result = minimize_scalar(loss, method="bounded", bounds=SPEC["calibration_bounds"])
    t = float(result.x) if result.success and result.fun < loss(1) else 1.0
    return dict(value=t, raw=loss(1), calibrated=loss(t), fitted=t != 1.0)


def classify(prob, prior):
    tri = three(prob)
    # Balanced decisions are a diagnostic; they do not replace raw probabilities.
    return tri.argmax(-1), (tri / three(np.asarray(prior))).argmax(-1)


def class_metrics(truth, pred):
    matrix = np.bincount(3 * truth + pred, minlength=9).reshape(3, 3)
    recall = matrix.diagonal() / matrix.sum(axis=1).clip(min=1)
    return dict(
        confusion=matrix.tolist(),
        predicted=matrix.sum(axis=0).tolist(),
        accuracy=float((truth == pred).mean()),
        recall=recall.tolist(),
        macro_recall=float(recall.mean()),
    )


def diagnostics(frame):
    closed = frame[frame.observed.notna()]
    t = np.array([0, 1, 1, 2])[buckets(closed.observed.to_numpy())]
    return {
        key: class_metrics(t, closed[key].to_numpy(dtype=int))
        for key in ("decision", "balanced")
    }


def source_hash():
    return digest(
        b"".join(
            f.read_bytes().replace(b"\r\n", b"\n")
            for f in sorted(Path(__file__).parent.glob("*.py"))
        )
    )


def inventory(path):
    return {
        file.relative_to(path).as_posix(): checksum(file)
        for file in sorted(path.rglob("*"))
        if file.is_file() and file != path / "checksums.json"
    }


def prepare(root, folder):
    jobs.check_mode()
    if trials.protected(SPEC["start"], SPEC["end"]):
        raise ValueError("受保护的影子区间")
    manifest = root / "history" / SPEC["archive"] / "manifest.json"
    meta = load(manifest)
    if meta["snapshot"] != SPEC["archive"] or meta["members"]["end"] != SPEC["end"]:
        raise ValueError("行情归档与协议不同")
    folder.mkdir(parents=True, exist_ok=False)
    save(
        folder / "registration.json",
        dict(
            spec=SPEC,
            created=utc(),
            manifest=checksum(manifest),
            source=source_hash(),
            torch=str(torch.__version__),
            cuda=torch.version.cuda,
            python=platform.python_version(),
            numpy=np.__version__,
            pandas=pd.__version__,
            device=torch.cuda.get_device_name(),
        ),
    )


def compare(active, truth, prob, score, start, stop, stride=1):
    # Censor all labels crossing this period's end. Missing exits are counted explicitly.
    ix = slice(start, stop - HORIZON, stride)
    d = dynamic.diagnostics(score[ix], prob[ix], truth[ix], active[ix])
    return dict(
        d["metrics"],
        majority=d["majority"],
        direction_ok=d["direction_ok"],
        censored=d["predictions"] - d["actuals"],
    )


def one_fold(folder, p, m, x, active, start, end, outputs, check, verify):
    train, cal = indices(start)
    test = np.arange(start, end)
    t = rows(active, train, m.y)
    v = rows(active, cal, m.y)
    q = rows(active, test)
    train_y = m.y[t]
    mu = x[t].mean(axis=0, dtype=float).astype("float32")
    sd = x[t].std(axis=0, dtype=float).clip(min=1e-6).astype("float32")
    counts = np.bincount(buckets(train_y), minlength=4)
    if min(counts) < 10:
        raise ValueError("训练段四分类样本不足")
    prior = counts / counts.sum()
    weight = np.sqrt(0.25 / prior)
    train_x = sequences(x, t, mu, sd) if not verify else None
    sparse = np.zeros_like(active)
    sparse[train] = active[train]
    linear = dynamic.fit(m, sparse, cal[0] - SPEC["embargo"])
    returns, positive = dynamic.predict(linear, m.x[q])
    outputs[BASELINE][0][q] = positive
    outputs[BASELINE][1][q] = returns

    def day(i):
        return str(p.dates[i].date())

    info = dict(
        first_train=day(train[0]),
        last_train=day(train[-1]),
        last_train_label=day(train[-1] + HORIZON),
        first_calibration=day(cal[0]),
        last_calibration_label=day(cal[-1] + HORIZON),
        first_test=day(start),
        last_test=day(end - 1),
        train_samples=len(t[0]),
        train_dates=len(train),
        calibration_samples=len(v[0]),
        predictions=len(q[0]),
        priors=prior.tolist(),
        mean=mu.tolist(),
        std=sd.tolist(),
        linear=linear,
        seeds={},
    )
    draws = []
    if not verify:
        folder.mkdir()
    for seed, name in zip(SPEC["seeds"], SEEDS):
        check()
        file = folder / (name + ".pt")
        if not verify:
            began = time.monotonic()
            model, loss = train_model(train_x, train_y, seed, weight, check)
            torch.save(model.cpu().state_dict(), file)
            print(folder.name, name, "cuda", len(t[0]), "loss", loss[-1], flush=True)
            elapsed = round(time.monotonic() - began, 3)
        model = Temporal()
        model.load_state_dict(
            torch.load(file, map_location="cpu", weights_only=True), strict=True
        )
        model.eval().cuda()
        params = sum(w.numel() for w in model.parameters())
        val = predict(model, x, v, mu, sd, weight, check)
        temp = temperature(val[:, :4], buckets(m.y[v]))
        result = predict(model, x, q, mu, sd, weight, check)
        probabilities = softmax(result[:, :4] / temp["value"], axis=1)
        draws.append(probabilities)
        outputs[name][0][q] = probabilities[:, 2:].sum(1)
        outputs[name][1][q] = result[:, 4]
        meta = dict(parameters=params, calibration=temp, weights=checksum(file))
        if verify:
            old = load(folder / "fit.json")["seeds"][name]
            meta.update(losses=old["losses"], seconds=old["seconds"])
        else:
            meta.update(losses=loss, seconds=elapsed)
        info["seeds"][name] = meta
    avg = np.mean(draws, axis=0)
    decision, balanced = classify(avg, prior)
    outputs[PRIMARY][0][q] = avg[:, 2:].sum(1)
    outputs[PRIMARY][1][q] = np.mean([outputs[k][1][q] for k in SEEDS], axis=0)
    scores = {
        k: compare(active, m.y, *value, start, end) for k, value in outputs.items()
    }
    info["metrics"] = scores
    # The final 20 decisions stay pending even if another fold follows.
    observed = m.y[q].copy()
    observed[q[0] + HORIZON >= end] = np.nan
    tri = three(avg)
    df = pd.DataFrame(
        dict(
            date=p.dates[q[0]],
            symbol=np.array(p.symbols)[q[1]],
            down=tri[:, 0],
            flat=tri[:, 1],
            up=tri[:, 2],
            decision=decision,
            balanced=balanced,
            observed=observed,
        )
    )
    for k, (prob, ret) in outputs.items():
        df[k + "_positive"] = prob[q]
        df[k + "_return"] = ret[q]
    info["classes"] = diagnostics(df)
    votes = df[[k + "_positive" for k in SEEDS]].to_numpy() > 0.5
    info["seed_disagreement"] = float(np.mean(votes.any(1) & ~votes.all(1)))
    path = folder / "predictions.parquet"
    if verify:
        pd.testing.assert_frame_equal(df, pd.read_parquet(path), check_exact=True)
        if info != load(folder / "fit.json"):
            raise ValueError("折内训练边界、校准或评估复核失败")
    else:
        save(folder / "fit.json", info)
        df.to_parquet(path, index=False)
    return info, df


def research(root, folder, verify=False):
    start = time.monotonic()
    jobs.check_mode()
    if not torch.cuda.is_available() or os.getenv("AFQ_TRAIN_DEVICE") != "cuda":
        raise RuntimeError("稳定性对照需要显式 CUDA 工作环境")
    if trials.protected(SPEC["start"], SPEC["end"]):
        raise ValueError("受保护的前瞻区间")
    torch.set_num_threads(2)
    torch.use_deterministic_algorithms(True)
    torch.backends.cudnn.benchmark = False
    torch.backends.cudnn.allow_tf32 = False
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.cuda.reset_peak_memory_stats()

    def check():
        if time.monotonic() - start > int(os.environ.get("AFQ_MAX_SECONDS", "3600")):
            raise TimeoutError("研究预算已用尽")
        if (jobs.resident_mb() or 0) > int(os.environ.get("AFQ_MAX_MEMORY_MB", "3072")):
            raise MemoryError("超出研究内存预算")

    spec = load(folder / "registration.json")
    meta = root / "history" / SPEC["archive"] / "manifest.json"
    if (
        spec["spec"] != SPEC
        or checksum(meta) != spec["manifest"]
        or source_hash() != spec["source"]
        or spec["torch"] != str(torch.__version__)
        or spec["device"] != torch.cuda.get_device_name()
    ):
        raise ValueError("工作环境、行情归档或预登记方案已变化")
    if verify:
        if inventory(folder) != load(folder / "checksums.json"):
            raise ValueError("动态研究证据不完整")
    elif len(list(folder.iterdir())) != 1:
        raise ValueError("已执行过的研究不可覆盖")
    p = dynamic_data.archive(
        root, load(meta), SPEC["start"], until=SPEC["end"], check=check
    )
    m = dynamic_data.samples(p)
    active = m.pool()
    x = features(m, active)
    n = len(p.dates)
    first, final = n - sum(SPEC["folds"]), n - SPEC["folds"][-1]
    outputs = {
        k: (np.full_like(m.y, np.nan), np.full_like(m.y, np.nan)) for k in METHODS
    }
    begin = first
    folds = []
    frames = []
    for j, length in enumerate(SPEC["folds"]):
        check()
        fold, frame = one_fold(
            folder / f"fold-{j + 1}",
            p,
            m,
            x,
            active,
            begin,
            begin + length,
            outputs,
            check,
            verify,
        )
        folds.append(fold)
        frames.append(frame)
        begin += length
        print(
            "verified" if verify else "trained",
            j + 1,
            "rows",
            len(frame),
            "rss",
            jobs.resident_mb(),
            flush=True,
        )

    phases = {}
    for phase, a, b, subset in [
        ("backtest", first, final, frames[:3]),
        ("paper", final, n, frames[3:]),
    ]:
        df = pd.concat(subset, ignore_index=True)
        # Pooled metrics include all decisions maturing within the phase, including fold crossings.
        coords = rows(active, np.arange(a, b))
        labels = m.y[coords].copy()
        labels[coords[0] + HORIZON >= b] = np.nan
        df["observed"] = labels
        by_name = {}
        for method in [*METHODS, "equal"]:
            check()
            score = None if method == "equal" else outputs[method][1]
            book = dynamic_ledger.replay(p, m, a, b, active, score)
            dest = folder / f"{phase}-{method}.json"
            if verify:
                if load(dest) != book:
                    raise ValueError(f"{phase} {method} 账本不一致")
            else:
                save(dest, book)
            info = {
                k: book[k]
                for k in (
                    "complete",
                    "blocked",
                    "net_return",
                    "max_drawdown",
                    "frozen",
                    "trades",
                    "fees_cents",
                )
            }
            if method != "equal":
                info["direction"] = compare(active, m.y, *outputs[method], a, b)
                info["spaced"] = compare(active, m.y, *outputs[method], a, b, HORIZON)
            by_name[method] = info
        pool = active[a:b]
        phases[phase] = dict(
            start=str(p.dates[a].date()),
            end=str(p.dates[b - 1].date()),
            sessions=b - a,
            min_pool=int(pool.sum(1).min()),
            max_pool=int(pool.sum(1).max()),
            symbols=int(pool.any(0).sum()),
            predicted=len(df),
            mature=int(df.observed.notna().sum()),
            pending=int(pool[-HORIZON:].sum()),
            missing=int((pool[:-HORIZON] & ~np.isfinite(m.y[a : b - HORIZON])).sum()),
            classes=diagnostics(df),
            methods=by_name,
        )
    blockers = []
    for j, f in enumerate(folds, 1):
        if not f["metrics"][PRIMARY]["direction_ok"]:
            blockers.append(f"第 {j} 折方向未通过")
    for phase, title in [("backtest", "历史回测"), ("paper", "历史模拟")]:
        members = phases[phase]["methods"]
        check_books = [members[PRIMARY], members["equal"]]
        if not all(
            bk["complete"] and bk["trades"] and not bk["frozen"] for bk in check_books
        ):
            blockers.append(title + "存在估值中断、冻结或无有效成交")
        elif members[PRIMARY]["net_return"] <= max(0, members["equal"]["net_return"]):
            blockers.append(title + "净收益未胜出")
        if not all(members[seed]["direction"]["direction_ok"] for seed in SEEDS):
            blockers.append(title + "跨种子方向不稳定")
    blockers.append("已见区间研究，不能替代独立前瞻")
    record = dict(
        protocol=spec,
        folds=folds,
        phases=phases,
        unique_symbols=int(active[first:].any(0).sum()),
        blocked=blockers,
        admitted=False,
        forward_days=0,
        live_trading=False,
    )
    if verify:
        stored = load(folder / "report.json")
        if any(stored[k] != v for k, v in record.items()):
            raise ValueError("汇总证据不一致")
        print(
            "verified all predictions, calibration, metrics and twelve ledgers",
            flush=True,
        )
    else:
        record.update(
            seconds=round(time.monotonic() - start, 3),
            peak_allocated_mib=native_resources.allocated_mb(peak=True),
            finished=utc(),
        )
        save(folder / "report.json", record)
        save(folder / "checksums.json", inventory(folder))
    return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["register", "train", "verify"])
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    arg = parser.parse_args()
    if arg.action == "register":
        prepare(arg.root, arg.output)
    else:
        research(arg.root, arg.output, verify=arg.action == "verify")
        if arg.action == "verify":
            save(
                arg.output.with_suffix(".verified.json"),
                dict(
                    checked=utc(),
                    report_sha256=checksum(arg.output / "report.json"),
                    index_sha256=checksum(arg.output / "checksums.json"),
                    protocol=SPEC["version"],
                    independent_process=True,
                    approval=False,
                ),
            )
