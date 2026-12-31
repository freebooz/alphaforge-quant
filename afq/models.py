"""Whole-date mini-batches for four-headed causal prediction and LambdaRank."""

import copy
import os
import time

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F
import lightgbm as lgb
from scipy.optimize import minimize
from scipy.special import expit
from scipy.stats import rankdata

from .data import HORIZON, WINDOW, save, load, digest
from . import resources
from .outcomes import design, logistic, ridge, scaler, predict_targets, direction_weights

EARLY_STOP_PATIENCE = 5


class Tiny(nn.Module):
    def __init__(self, width=32):
        super().__init__()
        blocks = []
        for dilation in (1, 2, 4, 8, 16):
            blocks.extend(
                [
                    nn.ConstantPad1d((2 * dilation, 0), 0),
                    nn.Conv1d(width, 64, 3, dilation=dilation),
                    nn.ReLU(),
                    nn.Dropout(0.2),
                ]
            )
            width = 64
        self.body = nn.Sequential(*blocks)
        self.head = nn.Linear(64, 4)

    def forward(self, x):
        return self.head(self.body(x.transpose(1, 2))[:, :, -1])


def losses(pred, y, active=None, class_weights=None):
    keep = torch.ones_like(y, dtype=torch.bool) if active is None else active.bool()
    if not keep.any():
        raise ValueError("无有效的训练样本")
    target = y / 0.10
    label = (y[keep] > 0).float()
    direction = F.binary_cross_entropy_with_logits(
        pred[..., 0][keep], label,
        weight=None if class_weights is None else class_weights[label.long()],
    )
    returns = F.huber_loss(pred[..., 1][keep], target[keep])
    gap = pred[:, :, 2].unsqueeze(2) - pred[:, :, 2].unsqueeze(1)
    valid = (y.unsqueeze(2) > y.unsqueeze(1)) & keep.unsqueeze(2) & keep.unsqueeze(1)
    ranking = F.softplus(-gap[valid]).mean() if valid.any() else pred[..., 2].sum() * 0
    err = target[keep] - pred[..., 3][keep]
    risk = torch.maximum(0.1 * err, -0.9 * err).mean()
    return torch.stack((direction, returns, ranking, risk))


def windows(x, length=WINDOW):
    return np.lib.stride_tricks.sliding_window_view(x, length, axis=0).transpose(
        0, 1, 3, 2
    )


def valid_dates(x):
    if len(x) < WINDOW:
        return np.array([], dtype=int)
    valid = np.isfinite(x).all(axis=(1, 2))
    return (
        np.flatnonzero(
            np.lib.stride_tricks.sliding_window_view(valid, WINDOW).all(axis=1)
        )
        + WINDOW
        - 1
    )


def split(decision, width=126, calibration=63):
    cal_end = decision - HORIZON
    cal_start = cal_end - calibration
    val_end = cal_start - HORIZON
    val_start = val_end - width
    train_end = val_start - HORIZON
    if train_end < 306:
        raise ValueError("训练区间不足")
    return (
        np.arange(179, train_end),
        np.arange(val_start, val_end),
        np.arange(cal_start, cal_end),
    )


def calibrate(logits, y):
    x = logits.ravel().astype(float)
    labels = (y.ravel() > 0).astype(float)
    if min(labels.sum(), len(labels) - labels.sum()) < 10:
        return [1.0, 0.0, False]

    def objective(w):
        score = x * w[0] + w[1]
        return np.mean(np.logaddexp(0, score) - labels * score) + 0.001 * np.sum(w * w)

    opt = minimize(objective, [1.0, 0.0], bounds=[(0, 10), (-6, 6)])
    return (
        [float(opt.x[0]), float(opt.x[1]), True] if opt.success else [1.0, 0.0, False]
    )


def guarded_calibration(logits, y):
    """Keep raw probabilities if the calibration fit would destroy discrimination."""
    candidate = calibrate(logits, y)
    raw = expit(np.asarray(logits, dtype=float))
    fitted = expit(candidate[0] * np.asarray(logits, dtype=float) + candidate[1])
    labels = np.asarray(y) > 0
    raw_brier = float(np.mean((raw - labels) ** 2))
    fitted_brier = float(np.mean((fitted - labels) ** 2))
    reject = (
        not candidate[2]
        or candidate[0] <= 0.05
        or fitted.std() < 0.001
        or fitted_brier >= raw_brier
    )
    audit = dict(
        proposal=candidate,
        rejected=bool(reject),
        raw_brier=raw_brier,
        fitted_brier=fitted_brier,
        up_share=float(labels.mean()),
        count=int(labels.size),
    )
    return ([1.0, 0.0, False] if reject else candidate), audit


class Forecast:
    def __init__(self, names, avg, sd):
        self.names = names
        self.avg = avg
        self.sd = sd
        self.net = Tiny(len(names))
        self.cal = [1.0, 0.0, False]
        self.comparison = None
        self.targets = {}
        self.checkpoint = None
        self.resumed_epochs = 0
        self.window = WINDOW
        self.telemetry = lambda _: None
        self.resources = {}
        self.blend = None
        self.expert = None
        self.sequence = None
        self.mixture = None

    def fit_controls(self, x, y, train, val, active, seed, check):
        """Same decisions, labels and validation boundary as the causal network."""
        xt, yt = x[train][active[train]], y[train][active[train]].astype(float)
        xv, yv = x[val][active[val]], y[val][active[val]].astype(float)
        card = scaler(xt)
        z = design(xt, card)
        card.update(
            logistic=logistic(z, yt, balanced=True),
            direction_weights=list(direction_weights(yt)),
            ridge=ridge(z, yt, 100.0, np.ones(len(z))).tolist(),
            up_share=float((yt > 0).mean()),
            count=int(len(yt)),
            seed=seed,
        )
        recent = train[train >= train[-1] - 755]
        sample = x[recent][active[recent]]
        obs = y[recent][active[recent]].astype(float)
        window = scaler(sample)
        matrix = design(sample, window)
        window.update(
            logistic=logistic(matrix, obs),
            ridge=ridge(matrix, obs, 100.0, np.ones(len(obs))).tolist(),
            start=int(recent[0]),
            end=int(recent[-1]),
            samples=len(obs),
        )
        card["rolling"] = window
        self.controls = {}
        for name, objective in (("probability", "binary"), ("return", "regression")):

            def samples(a, b, *, training=False):
                return lgb.Dataset(
                    a,
                    weight=(np.take(card["direction_weights"], (b > 0).astype(int))
                            if training and objective == "binary" else None),
                    label=(b > 0).astype(float) if objective == "binary" else b,
                    feature_name=self.names,
                )

            tree = lgb.train(
                dict(
                    objective=objective,
                    seed=seed,
                    deterministic=True,
                    force_col_wise=True,
                    learning_rate=0.05,
                    num_leaves=7,
                    min_data_in_leaf=60,
                    num_threads=2,
                    verbosity=-1,
                ),
                samples(xt, yt, training=True),
                num_boost_round=60,
                valid_sets=[samples(xv, yv)],
                callbacks=[lgb.early_stopping(8, verbose=False), lambda _: check()],
            )
            self.controls[name] = tree
            card[name + "_tree"] = tree.model_to_string()
        self.comparison = card

    def transform(self, x):
        return np.clip((x - self.avg) / self.sd, -8.0, 8.0).astype("float32")

    def indices(self, x, ids):
        ids = np.asarray(ids)
        if (
            ids.ndim != 1
            or not ids.size
            or ids.dtype.kind not in "iu"
            or ids.min() < self.window - 1
            or ids.max() >= len(x)
        ):
            raise ValueError("预测日期越界或历史窗口不足")
        return ids.astype(np.intp)

    @torch.inference_mode()
    def neural(self, x, ids, network=None):
        ids = self.indices(x, ids)
        network = self.net if network is None else network
        network.eval()
        # Slice before transformation: even intermediate prediction inputs are causal.
        feats = windows(self.transform(x[: max(ids) + 1]), self.window)
        device = next(network.parameters()).device
        parts = []
        for chunk in np.array_split(
            ids, max(1, int(np.ceil(len(ids) * x.shape[1] / 256)))
        ):
            batch = torch.tensor(
                feats[chunk - self.window + 1], dtype=torch.float32, device=device
            )
            parts.append(
                network(batch.flatten(0, 1))
                .reshape(len(chunk), x.shape[1], 4)
                .cpu()
                .numpy()
            )
        return np.concatenate(parts, axis=0)

    def train_tcn(self, x, y, train, val, epochs, seed, check, active):
        train, val = (self.indices(x, ids) for ids in (train, val))
        train, val = (ids[active[ids].any(1)] for ids in (train, val))
        if not len(train) or not len(val) or train.max() + HORIZON >= val.min():
            raise ValueError("训练与验证的有效交易日不足或标签重叠")
        policy = os.getenv("AFQ_TRAIN_DEVICE", "auto")
        if policy not in ("auto", "cpu", "cuda"):
            raise ValueError("无效训练设备")
        gpu = policy != "cpu" and torch.cuda.is_available()
        self.resources = dict(
            device="cpu", amp=False, batch_limit=256, requested=policy
        )
        if gpu:
            card = resources.training_gpu()
            free_mb = card["gpu_free_mb"]
            gpu = free_mb is not None and free_mb >= 512
            self.resources.update(gpu_free_mb=free_mb, gpu=card["gpu_name"])
        if gpu:
            initial = copy.deepcopy(self.net.state_dict())
            try:
                torch.cuda.reset_peak_memory_stats()
                self.resources.update(
                    device="cuda", amp=True, batch_limit=min(256, free_mb // 8)
                )
                self.net.cuda()
                self._optimize(x, y, train, val, epochs, seed, check, active)
                self.resources["peak_gpu_mb"] = resources.native.allocated_mb(peak=True)
                self.net.cpu()
                return
            except torch.cuda.OutOfMemoryError:
                self.resources.update(
                    device="cpu", amp=False, batch_limit=128, fallback="CUDA OOM"
                )
            self.net.cpu().load_state_dict(initial)
            torch.cuda.empty_cache()
        elif policy == "cuda":
            self.resources["fallback"] = "CUDA unavailable or low memory"
        self._optimize(x, y, train, val, epochs, seed, check, active)

    def _optimize(self, x, y, train, val, epochs, seed, check, active):
        device = next(self.net.parameters()).device
        amp = device.type == "cuda"
        scale = torch.amp.GradScaler("cuda", enabled=amp)
        optimizer = torch.optim.AdamW(
            self.net.parameters(), lr=0.001, weight_decay=0.0001
        )
        rng = np.random.default_rng(seed)
        schedule = torch.optim.lr_scheduler.ReduceLROnPlateau(
            optimizer, patience=1, factor=0.5, min_lr=1e-5
        )
        batch = max(1, self.resources["batch_limit"] // x.shape[1])
        feats = windows(self.transform(x[: max(train) + 1]), self.window)
        best, wait, state = float("inf"), 0, None
        self.history = []
        saved = self.checkpoint.read() if self.checkpoint else None
        if saved:
            self.net.load_state_dict(saved["current"])
            optimizer.load_state_dict(saved["optimizer"])
            if "schedule" in saved:
                schedule.load_state_dict(saved["schedule"])
            if amp and saved.get("cuda_rng") is not None:
                torch.cuda.set_rng_state(saved["cuda_rng"])
                scale.load_state_dict(saved["scale"])
            rng.bit_generator.state = saved["rng"]
            torch.set_rng_state(saved["torch_rng"])
            self.history, self.best_epoch = saved["history"], saved["best_epoch"]
            self.resumed_epochs = len(self.history)
            best, wait, state = saved["best"], saved["wait"], saved["state"]
        train_samples, validation_samples = int(active[train].sum()), int(active[val].sum())
        balance = torch.tensor(direction_weights(y[train][active[train]]),
                               device=device, dtype=torch.float32)
        for epoch in range(len(self.history), epochs):
            if wait >= EARLY_STOP_PATIENCE:
                break
            check()
            started = time.perf_counter()
            self.net.train()
            costs = []
            for ids in np.array_split(
                rng.permutation(train), int(np.ceil(len(train) / batch))
            ):
                check()
                xb = torch.tensor(
                    feats[ids - self.window + 1], dtype=torch.float32, device=device
                ).flatten(0, 1)
                yb = torch.tensor(y[ids], dtype=torch.float32, device=device)
                optimizer.zero_grad(set_to_none=True)
                with torch.autocast(device_type=device.type, enabled=amp):
                    pred = self.net(xb).reshape(*yb.shape, 4)
                terms = losses(
                    pred.float(), yb, torch.tensor(active[ids], device=device), balance
                )
                if not torch.isfinite(terms).all():
                    raise ValueError("多任务损失非有限")
                scale.scale(terms.mean()).backward()
                scale.unscale_(optimizer)
                nn.utils.clip_grad_norm_(
                    self.net.parameters(), 3.0, error_if_nonfinite=True
                )
                scale.step(optimizer)
                scale.update()
                costs.append(terms.detach().tolist())
            loss = losses(
                torch.from_numpy(self.neural(x, val)),
                torch.tensor(y[val], dtype=torch.float32),
                torch.tensor(active[val]),
            )
            score = loss.mean().item()
            if not np.isfinite(score):
                raise ValueError("验证损失非有限")
            self.history.append(
                {
                    "epoch": epoch + 1,
                    "lr": optimizer.param_groups[0]["lr"],
                    "training": np.mean(costs, axis=0).tolist(),
                    "validation": loss.tolist(),
                }
            )
            if score < best - 1e-6:
                best, wait, state = score, 0, copy.deepcopy(self.net.state_dict())
                self.best_epoch = epoch + 1
            else:
                wait += 1
            schedule.step(score)
            if self.checkpoint:
                check()
                self.checkpoint.write(
                    dict(
                        current=self.net.state_dict(),
                        optimizer=optimizer.state_dict(),
                        schedule=schedule.state_dict(),
                        cuda_rng=torch.cuda.get_rng_state() if amp else None,
                        scale=scale.state_dict(),
                        rng=rng.bit_generator.state,
                        torch_rng=torch.get_rng_state(),
                        history=self.history,
                        best_epoch=self.best_epoch,
                        best=best,
                        wait=wait,
                        state=state,
                    )
                )
            elapsed = time.perf_counter() - started
            self.telemetry(
                dict(
                    epoch=epoch + 1,
                    epochs=epochs,
                    training=float(np.mean(costs)),
                    validation=score,
                    best=self.best_epoch,
                    best_loss=float(best),
                    resumed=self.resumed_epochs,
                    checkpoint=bool(self.checkpoint),
                    wait=wait,
                    patience=EARLY_STOP_PATIENCE,
                    train_samples=train_samples,
                    validation_samples=validation_samples,
                    lr=self.history[-1]["lr"],
                    seconds=elapsed,
                    samples_per_second=train_samples / elapsed,
                    device=device.type,
                    gpu_mb=resources.native.allocated_mb() if amp else None,
                )
            )
        if state is None:
            raise ValueError("未产生有效检查点")
        self.net.load_state_dict(state)

    def fit(
        self, x, y, train, val, cal, epochs, seed, check=lambda: None, *, active=None
    ):
        if active is None:
            active = np.ones(y.shape, dtype=bool)
        if active.shape != y.shape:
            raise ValueError("训练成分维度不匹配")
        train, val, cal = (self.indices(x, ids) for ids in (train, val, cal))
        train, val, cal = (part[active[part].any(axis=1)] for part in (train, val, cal))
        if any(not len(part) for part in (train, val, cal)):
            raise ValueError("训练或校准没有当日有效成分")
        n = x.shape[1]
        if not 3 <= n <= 31:
            raise ValueError("首期支持 3 至 31 只股票 + SPY")
        if not (max(train) + HORIZON < min(val) and max(val) + HORIZON < min(cal)):
            raise ValueError("标签跨越保留区间")
        if not np.isfinite(y[np.r_[train, val, cal]]).all():
            raise ValueError("标签未成熟")
        self.train_tcn(x, y, train, val, epochs, seed, check, active)
        check()
        self.cal, self.calibration_audit = guarded_calibration(
            self.neural(x, cal)[..., 0][active[cal]], y[cal][active[cal]]
        )
        self.fit_controls(x, y, train, val, active, seed, check)
        # Fit a final calibration on later observations. No trades, test labels or
        # future pool membership enter this fit. Keep the frozen equal weights.
        self.blend = None
        use = active[cal]
        linear = expit(
            design(x[cal][use], self.comparison) @ self.comparison["logistic"]
        )
        trees = self.controls["probability"].predict(x[cal][use], num_threads=2)
        # The blend calibrator must not train on a component fitted to its own labels.
        tcn = expit(self.neural(x, cal)[..., 0][use])
        self.raw_blend = True
        p = ((tcn + linear + trees) / 3).clip(1e-7, 1 - 1e-7)
        self.blend, self.calibration_audit["blend"] = guarded_calibration(
            np.log(p / (1 - p)), y[cal][use]
        )

        def grouped(ids):
            ids = ids[active[ids].sum(axis=1) >= 2]
            if not len(ids):
                raise ValueError("排序学习至少需要两只有效股票")
            use = active[ids]
            labels = rankdata(
                np.where(use, y[ids], np.nan), axis=1, method="min", nan_policy="omit"
            )
            return lgb.Dataset(
                x[ids][use],
                label=(labels[use] - 1).astype(int),
                group=use.sum(axis=1).astype(np.int32),
                feature_name=self.names,
            )

        self.tree = lgb.train(
            {
                "objective": "lambdarank",
                "metric": "ndcg",
                "ndcg_eval_at": [3],
                "num_leaves": 15,
                "learning_rate": 0.04,
                "min_data_in_leaf": 40,
                "num_threads": 2,
                "force_col_wise": True,
                "seed": seed,
                "deterministic": True,
                "verbosity": -1,
            },
            grouped(train),
            num_boost_round=80,
            valid_sets=[grouped(val)],
            callbacks=[lgb.early_stopping(10, verbose=False), lambda _: check()],
        )
        return self

    def predict(self, x, ids, names, *, active=None):
        if list(names) != self.names:
            raise ValueError("特征顺序或版本不一致")
        n = x.shape[1]
        p = self.neural(x, ids)
        tree = self.tree.predict(
            x[ids].reshape(-1, x.shape[-1]), num_threads=2
        ).reshape(len(ids), n)
        a, b, _ = self.cal
        outputs = {
            "raw_probability": expit(p[..., 0]),
            "probability": expit(p[..., 0] * a + b),
            "expected_return": p[..., 1] * 0.1,
            "tcn": p[..., 2],
            "q10": p[..., 3] * 0.1,
            "lightgbm": tree,
        }
        use = np.ones(tree.shape, dtype=bool) if active is None else active[ids]

        def ranks(values):
            return np.nan_to_num(
                rankdata(np.where(use, values, np.nan), axis=1, nan_policy="omit")
            )

        outputs["ensemble"] = (ranks(tree) + ranks(p[..., 2])) / (
            2 * use.sum(axis=1, keepdims=True).clip(min=1)
        )
        if self.comparison is not None:
            card = self.comparison
            z = design(x[ids], card)
            outputs["linear"] = z @ card["ridge"]
            if "statistics" in card:
                from .model_statistics import predict

                outputs.update(predict(x, ids, names, z, card))
            outputs["linear_probability"] = expit(z @ card["logistic"])
            rolling = card["rolling"]
            short = design(x[ids], rolling)
            outputs["rolling"] = short @ rolling["ridge"]
            outputs["rolling_probability"] = expit(short @ rolling["logistic"])
            for key, booster in self.controls.items():
                outputs["lightgbm_" + key] = booster.predict(
                    x[ids].reshape(-1, x.shape[-1]), num_threads=2
                ).reshape(len(ids), n)
            outputs["tcn_probability"] = outputs["probability"]
            outputs["tcn_return"] = outputs["expected_return"]
            outputs["probability"] = (
                outputs[
                    "raw_probability"
                    if getattr(self, "raw_blend", False)
                    else "tcn_probability"
                ]
                + outputs["linear_probability"]
                + outputs["lightgbm_probability"]
            ) / 3
            if self.blend is not None:
                p = outputs["probability"].clip(1e-7, 1 - 1e-7)
                outputs["blend_raw"] = p
                outputs["probability"] = expit(
                    self.blend[0] * np.log(p / (1 - p)) + self.blend[1]
                )
                outputs["disagreement"] = np.std(
                    [
                        outputs[k + "_probability"]
                        for k in ("linear", "tcn", "lightgbm")
                    ],
                    axis=0,
                )
            outputs["expected_return"] = (
                outputs["tcn_return"] + outputs["linear"] + outputs["lightgbm_return"]
            ) / 3
            outputs.update(predict_targets(x[ids], self.targets))
            if self.expert is not None:
                from .model_temporal import blend

                seq = self.neural(x, ids, self.expert)
                outputs.update(
                    sequence_probability=expit(seq[..., 0]),
                    sequence_return=seq[..., 1] * 0.1,
                    sequence=seq[..., 2],
                )
                if self.mixture:
                    blend(self, x[ids], outputs, ranks, use)
        if not all(np.isfinite(v).all() for v in outputs.values()):
            raise ValueError("模型产生无效预测")
        return outputs

    def save(self, path, extra):
        path.mkdir(parents=True, exist_ok=True)
        torch.save(self.net.state_dict(), path / "weights.pt")
        self.tree.save_model(str(path / "ranker.txt"))
        files = ["weights.pt", "ranker.txt"]
        if self.expert is not None:
            torch.save(self.expert.state_dict(), path / "sequence.pt")
            files.append("sequence.pt")
        meta = dict(
            extra,
            comparison=self.comparison,
            horizons=self.targets,
            calibration_audit=self.calibration_audit,
            resumed_epochs=self.resumed_epochs,
            names=self.names,
            mean=self.avg.tolist(),
            sd=self.sd.tolist(),
            calibration=self.cal,
            blend=self.blend,
            raw_blend=getattr(self, "raw_blend", False),
            mixture=self.mixture,
            sequence=self.sequence,
            window=self.window,
            resources=self.resources,
            parameters=sum(p.numel() for p in self.net.parameters())
            + (self.sequence or {}).get("parameters", 0),
            best_epoch=self.best_epoch,
            loss=self.history,
            hashes={f: digest((path / f).read_bytes()) for f in files},
        )
        save(path / "model.json", meta)
        return meta

    @classmethod
    def reload(cls, path, names, axis=None):
        meta = load(path / "model.json")
        if names != meta["names"] or (axis is not None and meta.get("axis") != axis):
            raise ValueError("输入不兼容")
        files = ["weights.pt", "ranker.txt"]
        if meta.get("sequence"):
            files.append("sequence.pt")
        for f in files:
            if digest((path / f).read_bytes()) != meta["hashes"][f]:
                raise ValueError("模型文件校验失败")
        obj = cls(
            names,
            np.array(meta["mean"], dtype="float32"),
            np.array(meta["sd"], dtype="float32"),
        )
        obj.net.load_state_dict(
            torch.load(path / "weights.pt", map_location="cpu", weights_only=True)
        )
        obj.cal = meta["calibration"]
        obj.window = meta.get("window", WINDOW)
        obj.blend = meta.get("blend")
        obj.raw_blend = meta.get("raw_blend", False)
        obj.sequence = meta.get("sequence")
        obj.mixture = meta.get("mixture")
        if obj.sequence:
            from .model_temporal import Sequence

            obj.expert = Sequence(
                len(names), obj.sequence["kind"], obj.sequence["width"], obj.window
            )
            obj.expert.load_state_dict(
                torch.load(path / "sequence.pt", map_location="cpu", weights_only=True)
            )
        obj.targets = meta.get("horizons", {})
        obj.comparison = meta.get("comparison")
        if obj.comparison is not None:
            obj.controls = {
                k: lgb.Booster(model_str=obj.comparison[k + "_tree"])
                for k in ("probability", "return")
            }
        obj.tree = lgb.Booster(model_file=str(path / "ranker.txt"))
        return obj
