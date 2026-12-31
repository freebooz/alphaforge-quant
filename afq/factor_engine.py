"""Typed, strictly trailing daily expressions. Immutable factor revisions."""

from .rooms import current as room_context
import ast
import io
import re
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .data import atomic, digest, load, save

ENGINE = "daily-3.0.1"
HORIZONS = (1, 3, 5, 10, 20, 60, 120, 250)
# Unit exponents for price and split-adjusted shares.
U = (0, 0)
FIELDS = {
    "tr": U,
    "ret": U,
    "market": U,
    "gap": U,
    "intraday": U,
    "range_pct": U,
    "breadth": U,
    "close": (1, 0),
    "open": (1, 0),
    "high": (1, 0),
    "low": (1, 0),
    "volume": (0, 1),
    "amount": (1, 1),
}
NEEDS = {
    "估值": "eps_ttm,book_value,shares",
    "成长": "revenue_ttm,prior_revenue",
    "财务质量": "net_income,equity",
    "行业中性化": "industry,market_cap",
    "微观结构": "bid,ask,depth,trades",
    "宏观经济": "yields,vintages",
    "新闻情绪": "text,published_at,received_at",
    "分钟行情": "minute_bars,venue",
    "真实 VWAP": "trade_price,trade_size",
}
WINDOW = set(
    "mean median std var minimum maximum lag diff pct ema wma z skew kurt quantile".split()
)
PAIR = {"corr", "cov", "beta", "resid"}
UNARY = {
    "abs",
    "log",
    "exp",
    "rank",
    "csz",
    "robust",
    "winsor",
    "minmax",
    "iqr",
    "madclip",
    "neg",
    "positive",
    "negative",
    "sign",
}
FUNCTIONS = sorted(WINDOW | PAIR | UNARY | {"add", "sub", "mul", "div"})


@dataclass(frozen=True)
class Node:
    key: str
    unit: tuple
    lookback: int
    fn: str
    args: tuple = ()
    param: tuple = ()
    recursive: bool = False


def parse(expr):
    if len(expr) > 384 or not re.fullmatch(r"[a-zA-Z0-9_.,()+*/ \-]+", expr):
        raise ValueError("表达式仅允许字段、数字和受控算子")
    try:
        root = ast.parse(expr.strip(), mode="eval").body
    except (SyntaxError, RecursionError, ValueError):
        raise ValueError("表达式语法错误") from None
    if len(list(ast.walk(root))) > 100:
        raise ValueError("公式过于复杂")

    def literal(n):
        if (
            not isinstance(n, ast.Constant)
            or type(n.value) not in (float, int)
            or not abs(n.value) <= 10000
        ):
            raise ValueError("需要有限数值参数")
        return n.value

    def visit(n):
        if isinstance(n, ast.Name) and n.id in FIELDS:
            return Node(n.id, FIELDS[n.id], 1, "field")
        if isinstance(n, ast.Constant):
            v = literal(n)
            return Node(str(float(v)), U, 1, "number", param=(v,))
        if isinstance(n, ast.BinOp):
            fn = {ast.Add: "add", ast.Sub: "sub", ast.Mult: "mul", ast.Div: "div"}.get(
                type(n.op)
            )
            items = [n.left, n.right]
        elif isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            fn, items = "neg", [n.operand]
        elif (
            isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords
        ):
            fn, items = n.func.id, n.args
        else:
            raise ValueError("未知字段或无效语法")
        if fn not in FUNCTIONS:
            raise ValueError("不支持该算子")
        count = 2 if fn in PAIR or fn in ("add", "sub", "mul", "div") else 1
        needed = int(fn in WINDOW | PAIR) + int(fn == "quantile")
        if len(items) != count + needed:
            raise ValueError("参数数量错误")
        par = tuple(map(literal, items[count:]))
        if par and (
            type(par[0]) is not int
            or not (1 if fn in ("lag", "diff", "pct") else 2) <= par[0] <= 504
        ):
            raise ValueError("窗口必须为正整数，最大 504")
        if len(par) == 2 and not 0 <= par[1] <= 1:
            raise ValueError("分位数越界")
        args = tuple(map(visit, items[:count]))
        if fn in ("mul", "add", "corr", "cov"):
            args = tuple(sorted(args, key=lambda x: x.key))
        a, b = args[0], args[-1]
        u = a.unit
        if fn in WINDOW | PAIR | (UNARY - {"neg"}) and any(
            not dependencies(arg) for arg in args
        ):
            raise ValueError("时序和截面算子需要数据字段")
        if fn == "div" and b.fn == "number" and b.param[0] == 0:
            raise ValueError("分母恒为零")
        if fn in ("add", "sub") and u != b.unit:
            raise ValueError("加减单位不一致")
        if fn in ("log", "exp") and u != U:
            raise ValueError("对数与指数要求无量纲")
        if fn in ("sub", "div") and a.key == b.key:
            raise ValueError("恒定表达式")
        if fn in ("mul", "div", "cov", "beta", "var"):
            u = tuple(
                x + (-y if fn in ("div", "beta") else y) for x, y in zip(u, b.unit)
            )
        if fn in (
            "rank",
            "csz",
            "robust",
            "pct",
            "z",
            "corr",
            "skew",
            "kurt",
            "sign",
            "minmax",
            "iqr",
        ):
            u = U
        if fn in ("mul", "add") and a.fn == "number" and a.param[0] == int(fn == "mul"):
            return b
        length = max(x.lookback for x in args) + (
            par[0] - int(fn not in ("lag", "diff", "pct")) if par else 0
        )
        key = fn + "(" + ",".join([x.key for x in args] + [str(v) for v in par]) + ")"
        return Node(
            key, u, length, fn, args, par, fn == "ema" or any(x.recursive for x in args)
        )

    node = visit(root)
    if not dependencies(node) or node.lookback > 756:
        raise ValueError("无有效数据依赖或回看过长")
    return node


def dependencies(n):
    if n.fn == "field":
        return {n.key}
    return set().union(*(dependencies(x) for x in n.args))


def define(name, category, expr, source="预置", **extra):
    node = parse(expr)
    return dict(
        id=digest((ENGINE + node.key).encode())[:20],
        name=name,
        category=category,
        expr=expr,
        source=source,
        canonical=node.key,
        fields=sorted(dependencies(node)),
        window=node.lookback,
        recursive=node.recursive,
        **extra,
    )


def presets():
    result = [
        define(f"{n} 日收益", "价格动量", f"pct(tr,{n})")
        for n in (1, 3, 5, 10, 20, 60, 120, 250)
    ]
    for n in (5, 20, 60, 120):
        for title, cat, formula in [
            ("反转", "反转", "-pct(tr,N)"),
            ("风险调整动量", "价格动量", "pct(tr,N)/std(ret,N)"),
            ("均线偏离", "技术分析", "tr/mean(tr,N)-1"),
            ("波动率", "波动风险", "std(ret,N)"),
            ("相对成交量", "量价", "volume/mean(volume,N)"),
            ("量价联动", "量价", "corr(ret,pct(volume,1),N)"),
            ("市场超额", "价格动量", "pct(tr,N)-pct(market,N)"),
            ("距高点", "波动风险", "tr/maximum(tr,N)-1"),
        ]:
            result.append(define(f"{n} 日{title}", cat, formula.replace("N", str(n))))
    for row in """动量加速度 价格动量 pct(tr,5)-5*mean(ret,20)
缺口反转 反转 -gap
异常收益反转 反转 -resid(ret,pct(market,1),60)
通道位置 技术分析 (tr-minimum(tr,20))/(maximum(tr,20)-minimum(tr,20))
RSI 技术分析 mean(positive(ret),14)/mean(abs(ret),14)
ATR占比 技术分析 mean(range_pct,14)
MACD相对值 技术分析 (ema(tr,12)-ema(tr,26))/tr
布林带宽 技术分析 4*std(tr,20)/mean(tr,20)
价格偏离 反转 -z(tr,20)
下行波动 波动风险 std(negative(ret),20)
上行波动 波动风险 std(positive(ret),20)
偏度 波动风险 skew(ret,60)
峰度 波动风险 kurt(ret,60)
尾部收益 波动风险 quantile(ret,120,0.05)
市场贝塔 波动风险 beta(ret,pct(market,1),60)
特质波动 波动风险 std(resid(ret,pct(market,1),60),20)
波动聚集 波动风险 corr(abs(ret),lag(abs(ret),1),60)
最大回撤 波动风险 minimum(tr/maximum(tr,60)-1,60)
成交额冲击 流动性 mean(abs(ret)/amount,20)
成交额变化 量价 pct(amount,5)
异常成交量 量价 z(volume,20)
成交持续性 量价 corr(volume,lag(volume,1),20)
方向量价 量价 sign(ret)*volume/mean(volume,20)
市场趋势 市场环境 pct(market,60)
市场波动 市场环境 std(pct(market,1),20)
上涨比例 市场环境 breadth
跳空延续 价格动量 mean(gap,20)
日内反转 反转 -mean(intraday,5)
跳月动量 价格动量 lag(pct(tr,230),20)
短长均线比 技术分析 mean(tr,5)/mean(tr,60)-1
双均线量差 量价 mean(volume,5)/mean(volume,60)-1
量价背离 量价 rank(pct(tr,20))-rank(pct(volume,20))
成交额离散度 流动性 std(amount,20)/mean(amount,20)
低流动性暴露 流动性 -rank(mean(amount,60))
成交额趋势 流动性 mean(amount,20)/mean(amount,120)-1
价差振幅 流动性 mean((high-low)/close,20)
下行半方差 波动风险 mean(negative(ret)*negative(ret),60)
收益尾部比 波动风险 quantile(ret,120,0.95)/abs(quantile(ret,120,0.05))
市场宽度变化 市场环境 diff(mean(breadth,5),20)
市场回撤 市场环境 market/maximum(market,120)-1""".splitlines():
        result.append(define(*row.split()))
    return result


def inputs(panel, active):
    c = panel["close"]
    prev = c.shift() / panel["split"]
    ret = (c + panel["dividend"]) / prev - 1
    tr = (1 + ret).cumprod()
    tr.iloc[0] = 1.0

    def broadcast(s):
        return pd.DataFrame({k: s for k in c.columns[:-1]})

    v = panel["volume"] / panel["split"].cumprod()
    vals = dict(
        tr=tr,
        ret=ret,
        market=broadcast(tr[room_context.get().benchmark]),
        gap=panel["open"] / prev - 1,
        intraday=c / panel["open"] - 1,
        amount=c * panel["volume"],
        volume=v,
        range_pct=(np.maximum(panel["high"], prev) - np.minimum(panel["low"], prev))
        / c,
        breadth=broadcast(
            ret.iloc[:, :-1].gt(0).where(active & ret.iloc[:, :-1].notna()).mean(axis=1)
        ),
    )
    for k in ("open", "high", "low", "close"):
        vals[k] = panel[k] * panel["split"].cumprod()
    return {k: x.loc[:, c.columns[:-1]].astype(float) for k, x in vals.items()}


def divide(a, b):
    if np.isscalar(b):
        if not b:
            raise ValueError("分母恒为零")
        return a / b
    return a / b.where(b.abs() > 1e-15)


def apply(n, x, y, active):
    f = n.fn
    if f == "neg":
        return -x
    if f == "add":
        return x + y
    if f == "mul":
        return x * y
    if f == "sub":
        return x - y
    if f == "div":
        return divide(x, y)
    if np.isscalar(x) or (f in PAIR and np.isscalar(y)):
        raise ValueError("要求时间序列")
    if f == "abs":
        return x.abs()
    if f == "positive":
        return x.clip(lower=0)
    if f == "negative":
        return x.clip(upper=0)
    if f == "sign":
        return np.sign(x)
    if f == "log":
        return np.log(x.where(x > 0))
    if f == "exp":
        return np.exp(x.where(x < 700))
    if f in ("rank", "csz", "winsor", "robust", "minmax", "iqr", "madclip"):
        z = x.where(active)
        if f == "rank":
            return z.rank(axis=1, pct=True)
        if f == "winsor":
            return z.clip(z.quantile(0.025, axis=1), z.quantile(0.975, axis=1), axis=0)
        if f == "minmax":
            lo = z.min(axis=1)
            span = z.max(axis=1) - lo
            return z.sub(lo, axis=0).div(span.where(span > 0), axis=0)
        if f == "iqr":
            lo, hi = z.quantile(0.25, axis=1), z.quantile(0.75, axis=1)
            margin = 1.5 * (hi - lo)
            return (
                (z.lt(lo - margin, axis=0) | z.gt(hi + margin, axis=0))
                .astype(float)
                .where(z.notna())
            )
        if f == "madclip":
            center = z.median(axis=1)
            spread = 3 * 1.4826 * z.sub(center, axis=0).abs().median(axis=1)
            return z.clip(center - spread, center + spread, axis=0)
        m = z.median(axis=1) if f == "robust" else z.mean(axis=1)
        d = z.sub(m, axis=0)
        sd = d.abs().median(axis=1) * 1.4826 if f == "robust" else z.std(axis=1)
        return d.div(sd.where(sd > 1e-12), axis=0)
    w = n.param[0]
    roll = x.rolling(w)
    if f == "pct":
        return divide(x, x.shift(w)) - 1
    if f == "lag":
        return x.shift(w)
    if f == "diff":
        return x.diff(w)
    if f == "ema":
        return x.ewm(span=w, adjust=False, min_periods=w).mean()
    if f == "wma":
        weights = np.arange(1, w + 1, dtype=float)
        return roll.apply(np.dot, raw=True, args=(weights / weights.sum(),))
    if f == "quantile":
        return roll.quantile(n.param[1])
    if f == "z":
        return divide(x - roll.mean(), roll.std())
    if f in PAIR:
        if f == "corr":
            result = roll.corr(y)
            return result.where(
                np.isfinite(result)
                & (roll.max() > roll.min())
                & (y.rolling(w).max() > y.rolling(w).min())
            ).clip(-1, 1)
        cov = roll.cov(y)
        if f == "cov":
            return cov
        slope = divide(cov, y.rolling(w).var())
        return (
            slope
            if f == "beta"
            else x - roll.mean() - slope * (y - y.rolling(w).mean())
        )
    return getattr(roll, {"maximum": "max", "minimum": "min"}.get(f, f))()


class Engine:
    def __init__(self, fields, active):
        self.fields, self.active, self.memo = fields, active, {}

    def compute(self, n):
        if n.fn == "field":
            return self.fields[n.key]
        if n.fn == "number":
            return n.param[0]
        if n.key not in self.memo:
            a = [self.compute(v) for v in n.args]
            with np.errstate(all="ignore"):
                v = apply(n, a[0], a[-1], self.active)
            self.memo[n.key] = (
                v.replace([np.inf, -np.inf], np.nan) if not np.isscalar(v) else v
            )
        return self.memo[n.key]


class Store:
    """Reuse verified prefixes only. Corporate actions and recursive operators can affect the entire suffix."""

    def __init__(self, root, panel, active, meta):
        self.base = root / "factor-cache" / ENGINE / "masked-v2"
        self.directory = self.base / meta["sha256"]
        self.fields = inputs(panel, active)
        self.active = active
        self.index = panel["close"].index
        self.engines = {}
        self.hits = self.incremental = 0
        self.previous = None
        self.meta = meta
        self.keys = pd.util.hash_pandas_object(
            pd.concat(
                [panel[k] for k in sorted(panel)]
                + [pd.DataFrame(active, index=self.index)],
                axis=1,
            ),
            index=True,
        ).to_numpy()
        self.axis = list(panel["close"].columns)
        self.ref = self.base / (digest(str(self.axis).encode()) + ".json")
        if self.ref.exists():
            past = load(self.ref)
            if past["axis"] == self.axis and past["hash"] != meta["sha256"]:
                old = past["rows"]
                prefix = next(
                    (i for i, (x, y) in enumerate(zip(old, self.keys)) if x != y),
                    min(len(old), len(self.keys)),
                )
                if prefix:
                    self.previous = (self.base / past["hash"], prefix)

    def finish(self):
        save(
            self.ref,
            dict(rows=self.keys.tolist(), axis=self.axis, hash=self.meta["sha256"]),
        )

    def read(self, folder, key, canonical, prefix=None):
        f = folder / (key + ".parquet")
        seal = f.with_suffix(".json")
        try:
            proof = load(seal)
            length = len(self.index) if prefix is None else prefix
            if (
                proof["definition"] != canonical
                or proof["axis"] != self.axis
                or proof["rows"][:length] != self.keys[:length].tolist()
                or digest(raw := f.read_bytes()) != proof["sha"]
            ):
                return None
            frame = pd.read_parquet(io.BytesIO(raw))
            if (
                list(frame.columns) != self.axis[:-1]
                or not frame.index[:length].equals(self.index[:length])
                or (prefix is None and len(frame) != length)
            ):
                return None
            return frame
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def value(self, spec):
        n = parse(spec["expr"])
        key = spec["id"]
        if spec["canonical"] != n.key or key != digest((ENGINE + n.key).encode())[:20]:
            raise ValueError("因子定义与已登记版本不匹配")
        v = self.read(self.directory, key, n.key)
        if v is not None:
            self.hits += 1
            return v
        prior = None
        if self.previous and not n.recursive:
            folder, first = self.previous
            prior = self.read(folder, key, n.key, first)
        start = 0 if prior is None else max(0, first - max(252, n.lookback))
        if start not in self.engines:
            self.engines[start] = Engine(
                {k: v.iloc[start:] for k, v in self.fields.items()}, self.active[start:]
            )
        v = self.engines[start].compute(n).where(self.active[start:])
        if prior is not None:
            v = pd.concat([prior.iloc[:first], v.iloc[first - start :]])
            self.incremental += 1
        raw = v.to_parquet()
        f = self.directory / (key + ".parquet")
        atomic(f, raw)
        save(
            f.with_suffix(".json"),
            dict(
                sha=digest(raw),
                definition=spec["canonical"],
                axis=self.axis,
                rows=self.keys.tolist(),
            ),
        )
        return v
