"""Content-addressed CN reference inputs. Jobs store the revision, never 'latest'."""

import hashlib
import json
import re
import os
from pathlib import Path
import tempfile
import numpy as np
import pandas as pd
from . import jobs, rooms

FILES = (
    "valuation-3a98b9915419.parquet",
    "index_daily-caa400e751f1.parquet",
    "dividends-cc7829b8aef3.parquet",
    "capital-current.parquet",
    "accounting-current.parquet",
    "industry-current.parquet",
    "amount-current.parquet",
)
MODES = ("none", "industry", "size", "both")


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def root():
    return jobs.ROOT / "shared" / "CN"


def publish():
    source = root()
    folder = source / "revisions"
    folder.mkdir(exist_ok=True)
    manifest = {}
    research = "research-current.parquet"
    for name in (*FILES, *([research] if (source / research).exists() else [])):
        path = source / name
        if (
            name == "index_daily-caa400e751f1.parquet"
            and (source / "benchmark-current.parquet").is_file()
        ):
            path = source / "benchmark-current.parquet"
        if (
            name == "valuation-3a98b9915419.parquet"
            and (source / "valuation-current.parquet").is_file()
        ):
            path = source / "valuation-current.parquet"
        if not path.is_file():
            raise ValueError("缺少输入 " + name)
        checksum = digest(path)
        dest = folder / (checksum + ".parquet")
        if not dest.exists():
            os.link(path, dest)
        if digest(dest) != checksum:
            raise ValueError("共享输入发生变化")
        manifest[name] = checksum
    raw = json.dumps(manifest, sort_keys=True).encode()
    revision = hashlib.sha256(raw).hexdigest()
    for dest, content in [
        (folder / (revision + ".json"), raw),
        (folder / "latest", revision.encode()),
    ]:
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
            tmp.write(content)
        Path(tmp.name).replace(dest)
    print("CN", revision)
    return revision


def latest():
    path = root() / "revisions" / "latest"
    return path.read_text().strip() if path.is_file() else ""


class Frozen:
    def __init__(self, revision):
        if not re.fullmatch("[0-9a-f]{64}", revision):
            raise ValueError("无效快照")
        self.folder = root() / "revisions"
        raw = (self.folder / (revision + ".json")).read_bytes()
        if hashlib.sha256(raw).hexdigest() != revision:
            raise ValueError("快照清单摘要不匹配")
        self.mapping = json.loads(raw)
        if set(self.mapping) - {"research-current.parquet"} != set(FILES):
            raise ValueError("快照缺失文件")
        self.checked = set()

    def __truediv__(self, key):
        checksum = self.mapping[key]
        if not re.fullmatch("[0-9a-f]{64}", checksum):
            raise ValueError("无效文件标识")
        path = self.folder / (checksum + ".parquet")
        if key not in self.checked:
            if digest(path) != checksum:
                raise ValueError("快照输入摘要校验失败")
            self.checked.add(key)
        return path


def settings():
    from .cn_lab import profile

    room = rooms.current.get()
    if room.market != "CN":
        return {}
    cfg = profile(details=True)
    if not cfg["names"]:
        return {}
    rev = latest()
    if not rev:
        raise ValueError("多源特征快照尚未就绪")
    return dict(
        cn_factors=cfg["names"],
        cn_bundle=dict(revision=rev, mode=cfg["mode"], workspace=room.schema),
    )


def industry(source, c):
    df = pd.read_parquet(source / "industry-current.parquet")
    df = df[df.symbol.isin(c.columns)].copy()
    df["pub"] = pd.to_datetime(df.pub) + pd.Timedelta(days=1)
    observations = df.pivot(index="pub", columns="symbol", values="industry").reindex(
        columns=c.columns
    )
    dates = pd.DataFrame(
        np.where(
            observations.notna(),
            observations.index.to_numpy(dtype="datetime64[ns]").astype("int64")[
                :, None
            ],
            np.nan,
        ),
        index=observations.index,
        columns=c.columns,
    )
    dates = dates.where(observations.notna()).ffill().reindex(c.index, method="ffill")
    ages = (
        c.index.to_numpy(dtype="datetime64[ns]").astype("int64")[:, None]
        - dates.to_numpy()
    )
    return (
        observations.ffill()
        .reindex(c.index, method="ffill")
        .where(ages <= pd.Timedelta(days=550).value)
    )


def residual(x, sector=None, cap=None):
    # Within-industry demeaning followed by partial regression on log capitalization.
    if sector is None and cap is None:
        return x
    good = np.isfinite(x)
    if sector is not None:
        good &= sector.notna()
    if cap is not None:
        good &= (cap > 0) & np.isfinite(cap)

    def demean(a):
        a = a.where(good)
        if sector is None:
            return a.sub(a.mean(axis=1), axis=0)
        flat = pd.DataFrame(
            dict(
                v=a.to_numpy().ravel(),
                g=sector.to_numpy().ravel(),
                d=np.repeat(np.arange(len(x)), len(x.columns)),
            )
        )
        groups = flat.groupby(["d", "g"], sort=False).v
        z = (flat.v - groups.transform("mean")).where(groups.transform("count") >= 2)
        return pd.DataFrame(
            z.to_numpy().reshape(x.shape), index=x.index, columns=x.columns
        )

    y = demean(x)
    if cap is None:
        return y
    z = demean(np.log(cap.where(good))).where(y.notna())
    denom = (z * z).sum(axis=1)
    beta = (z * y).sum(axis=1) / denom.where(denom > 1e-16)
    return y - z.mul(beta, axis=0)


def inputs(p, names, source, mode):
    from . import cn_cross, lake

    c = p["close"]
    dates = c.index
    if dates.tz is not None:
        for key, value in p.items():
            p[key] = value.set_axis(dates.tz_localize(None))
    c = p["close"]
    with lake.engine() as con:
        if "turnover" not in p and set(names) & {
            "alpha101_5",
            "alpha101_11",
            "alpha101_25",
            "alpha101_41",
            "alpha101_57",
            "amount_ma_20d",
            "sum_abs_rtn_amount_20d",
        }:
            amounts = con.execute(
                "SELECT symbol,day,turnover,close FROM read_parquet(?) WHERE day BETWEEN ? AND ? AND symbol IN (SELECT unnest(?))",
                [
                    str(source / "amount-current.parquet"),
                    c.index[0],
                    c.index[-1],
                    list(c.columns),
                ],
            ).df()
            wide = amounts.set_index(["day", "symbol"]).unstack()
            same = (wide["close"].reindex_like(c) - c).abs() < 0.005
            p["turnover"] = wide["turnover"].reindex_like(c).where(same)
        cn_cross.supplement(
            con, source, p, list(names) + (["size"] if mode in ("size", "both") else [])
        )
    return industry(source, c) if mode in ("industry", "both") else None, p.get(
        "mv"
    ) if mode in ("size", "both") else None


def tensor(panel, names, active, bundle):
    from .cn_matrix import compute, clean

    room = rooms.current.get()
    if room.market != "CN" or room.schema != bundle["workspace"]:
        raise ValueError("工作空间不匹配")
    p = {
        k: panel[k].iloc[:, :-1].where(active)
        for k in ("open", "close", "high", "low", "volume")
    }
    sector, cap = inputs(p, names, Frozen(bundle["revision"]), bundle["mode"])
    values = []
    flags = []
    for name in names:
        x = residual(clean(compute(name, p)).where(active), sector, cap)
        if not x.notna().any().any():
            raise ValueError("因子在该快照无有效输入：" + name)
        # Encode missing observations independently. No future or cross-workspace filling.
        observed = x.notna().to_numpy()
        value = x.fillna(x.median(axis=1), axis=0).fillna(0).to_numpy(dtype="float32")
        values.append(np.where(active, value, np.nan))
        flags.append(observed.astype("float32"))
    return np.stack(values + flags, axis=-1)
