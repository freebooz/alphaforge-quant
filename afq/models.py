"""Whole-date mini-batches for four-headed causal prediction and LambdaRank."""

import copy

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F
import lightgbm as lgb
from scipy.optimize import minimize
from scipy.special import expit
from scipy.stats import rankdata

from .data import HORIZON, WINDOW, save, load, digest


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


def losses(pred, y, active=None):
    keep = torch.ones_like(y, dtype=torch.bool) if active is None else active.bool()
    if not keep.any():
        raise ValueError("无有效的训练样本")
    target = y / 0.10
    direction = F.binary_cross_entropy_with_logits(
        pred[..., 0][keep], (y[keep] > 0).float()
    )
    returns = F.huber_loss(pred[..., 1][keep], target[keep])
    gap = pred[:, :, 2].unsqueeze(2) - pred[:, :, 2].unsqueeze(1)
    valid = (y.unsqueeze(2) > y.unsqueeze(1)) & keep.unsqueeze(2) & keep.unsqueeze(1)
    ranking = F.softplus(-gap[valid]).mean() if valid.any() else pred[..., 2].sum() * 0
    err = target[keep] - pred[..., 3][keep]
    risk = torch.maximum(0.1 * err, -0.9 * err).mean()
    return torch.stack((direction, returns, ranking, risk))


def windows(x):
    return np.lib.stride_tricks.sliding_window_view(x, WINDOW, axis=0).transpose(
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


class Forecast:
    def __init__(self, names, avg, sd):
        self.names = names
        self.avg = avg
        self.sd = sd
        self.net = Tiny(len(names))
        self.cal = [1.0, 0.0, False]

    def transform(self, x):
        return np.clip((x - self.avg) / self.sd, -8.0, 8.0).astype("float32")

    @torch.inference_mode()
    def neural(self, x, ids):
        self.net.eval()
        # Slice before transformation: even intermediate prediction inputs are causal.
        feats = windows(self.transform(x[: max(ids) + 1]))
        parts = []
        for chunk in np.array_split(ids, max(1, int(np.ceil(len(ids) / 48)))):
            batch = torch.tensor(feats[chunk - WINDOW + 1], dtype=torch.float32)
            parts.append(
                self.net(batch.flatten(0, 1)).reshape(len(chunk), x.shape[1], 4).numpy()
            )
        return np.concatenate(parts, axis=0)

    def train_tcn(self, x, y, train, val, epochs, seed, check, active):
        optimizer = torch.optim.AdamW(
            self.net.parameters(), lr=0.001, weight_decay=0.0001
        )
        rng = np.random.default_rng(seed)
        batch = max(1, 256 // x.shape[1])
        feats = windows(self.transform(x[: max(train) + 1]))
        best, wait, state = float("inf"), 0, None
        self.history = []
        for epoch in range(epochs):
            check()
            self.net.train()
            costs = []
            for ids in np.array_split(
                rng.permutation(train), int(np.ceil(len(train) / batch))
            ):
                check()
                xb = torch.tensor(feats[ids - WINDOW + 1], dtype=torch.float32).flatten(
                    0, 1
                )
                yb = torch.tensor(y[ids], dtype=torch.float32)
                optimizer.zero_grad(set_to_none=True)
                pred = self.net(xb).reshape(*yb.shape, 4)
                terms = losses(pred, yb, torch.tensor(active[ids]))
                if not torch.isfinite(terms).all():
                    raise ValueError("多任务损失非有限")
                terms.mean().backward()
                nn.utils.clip_grad_norm_(
                    self.net.parameters(), 3.0, error_if_nonfinite=True
                )
                optimizer.step()
                costs.append(terms.detach().tolist())
            loss = losses(
                torch.from_numpy(self.neural(x, val)),
                torch.tensor(y[val], dtype=torch.float32),
                torch.tensor(active[val]),
            )
            score = loss.mean().item()
            self.history.append(
                {
                    "epoch": epoch + 1,
                    "training": np.mean(costs, axis=0).tolist(),
                    "validation": loss.tolist(),
                }
            )
            if score < best - 1e-6:
                best, wait, state = score, 0, copy.deepcopy(self.net.state_dict())
                self.best_epoch = epoch + 1
            else:
                wait += 1
                if wait >= 5:
                    break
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
        self.cal = calibrate(
            self.neural(x, cal)[..., 0][active[cal]], y[cal][active[cal]]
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
        if not all(np.isfinite(v).all() for v in outputs.values()):
            raise ValueError("模型产生无效预测")
        return outputs

    def save(self, path, extra):
        path.mkdir(parents=True, exist_ok=True)
        torch.save(self.net.state_dict(), path / "weights.pt")
        self.tree.save_model(str(path / "ranker.txt"))
        meta = dict(
            extra,
            names=self.names,
            mean=self.avg.tolist(),
            sd=self.sd.tolist(),
            calibration=self.cal,
            parameters=sum(p.numel() for p in self.net.parameters()),
            best_epoch=self.best_epoch,
            loss=self.history,
            hashes={
                f: digest((path / f).read_bytes()) for f in ("weights.pt", "ranker.txt")
            },
        )
        save(path / "model.json", meta)
        return meta

    @classmethod
    def reload(cls, path, names, axis=None):
        meta = load(path / "model.json")
        if names != meta["names"] or (axis is not None and meta.get("axis") != axis):
            raise ValueError("输入不兼容")
        for f in ("weights.pt", "ranker.txt"):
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
        obj.tree = lgb.Booster(model_file=str(path / "ranker.txt"))
        return obj
