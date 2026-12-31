"""Reproducible, trailing inputs shared by backtests, live paper scoring and audit."""

import numpy as np

from . import factor_engine
from .data import features
from .outcomes import HORIZONS, ROUND_TRIP

# Do not accept arbitrary expressions or let future efficacy reports select columns.
EXPRESSIONS = {
    "return_3": "pct(tr,3)",
    "gap_reversal": "-gap",
    "acceleration": "pct(tr,5)-5*mean(ret,20)",
    "macd_relative": "(ema(tr,12)-ema(tr,26))/tr",
    "turnover_change": "pct(amount,5)",
    "worst_drawdown": "minimum(tr/maximum(tr,60)-1,60)",
}
VERSION = "daily-path-v3"
PERIODS = tuple(sorted((*HORIZONS, 3)))
V5 = "daily-path-v5"
NETWORKS = (
    "auto",
    "gru",
    "lstm",
    "cnn",
    "rnn",
    "mlp",
    "transformer",
    "patch",
    "attention_lstm",
    "cnn_lstm",
)


def recipe(window=60, band_bp=12, network=None, cn_factors=None, cn_bundle=None):
    if type(window) is not int or not 5 <= window <= 60:
        raise ValueError("因果卷积输入窗口须为 5 至 60 日")
    if type(band_bp) is not int or not 12 <= band_bp <= 500:
        raise ValueError("方向阈值须在 12 至 500 基点之间")
    presets = {p["expr"]: p for p in factor_engine.presets()}
    plan = dict(
        version=VERSION,
        window=window,
        band_bp=band_bp,
        cost=ROUND_TRIP,
        periods=list(PERIODS),
        engine=factor_engine.ENGINE,
        factors={key: presets[expr] for key, expr in EXPRESSIONS.items()},
        calibration="multinomial-temperature-v1",
        interval="calibration-absolute-residual-higher",
        coverage=0.90,
        penalties=[1, 100, 1000],
        histories=[None, 756],
        embargo=5,
        take_profit=0.05,
        stop_loss=0.05,
        tie="stop-first",
    )
    if network is not None:
        if network not in NETWORKS:
            raise ValueError("不支持的时序候选架构")
        plan.update(
            version=V5,
            network=network,
            periods=[*PERIODS, 120, 250],
            histories=[None, 756, 1260, 2520],
            risk_band=0.15,
            experts=["linear", "lightgbm", "tcn", "sequence"],
            purge=20,
            blend_days=30,
            min_regime_days=10,
        )
    if cn_factors:
        from .cn_matrix import PORTABLE,ALL
        import re
        if cn_bundle:
            from .cn_snapshot import MODES
            if not isinstance(cn_bundle,dict) or set(cn_bundle)!={"revision","mode","workspace"} or cn_bundle["mode"] not in MODES or not re.fullmatch(r"[0-9a-f]{64}",cn_bundle["revision"]):
                raise ValueError("无效多源快照")
        if not isinstance(cn_factors,list) or len(cn_factors)>202 or len(set(cn_factors))!=len(cn_factors) or set(cn_factors)-set(ALL if cn_bundle else PORTABLE):
            raise ValueError("无效的 A 股因子组合")
        plan.update(cn_factors=list(cn_factors),cn_engine="cn-panel-v1")
        if cn_bundle:plan.update(cn_engine="cn-panel-v2",cn_bundle=dict(cn_bundle))
    return plan


def require_enabled(db, plan):
    """Changes to catalog bindings stop new training/inference, never old replay."""
    from .factor_jobs import catalog

    live = {f["code"]: f for f in catalog(db)}
    for spec in plan["factors"].values():
        current = live.get(spec["id"])
        if (
            not current
            or not current["enabled"]
            or current["id"] != spec["id"]
            or current["canonical"] != spec["canonical"]
        ):
            raise ValueError(f"训练依赖因子已停用或换版，需重新验证 {spec['name']}")


def inputs(data, plan=None):
    panel, names, x, y = features(data)
    if plan is None:
        return panel, names, x, y
    if plan != recipe(plan["window"], plan["band_bp"], plan.get("network"),plan.get("cn_factors"),plan.get("cn_bundle")):
        raise ValueError("因子版本、时序窗口或标签协议与训练时不一致")
    from .validation import eligibility

    active = eligibility(panel)
    engine = factor_engine.Engine(factor_engine.inputs(panel, active), active)
    # Keep the declared order, including after JSON sort_keys serialization.
    values = [
        engine.compute(factor_engine.parse(plan["factors"][k]["expr"])).to_numpy()
        for k in EXPRESSIONS
    ]
    added = np.stack(values, axis=-1).astype("float32")
    names = [*names, *EXPRESSIONS]
    x = np.concatenate([x, added], axis=2)
    if plan.get("cn_factors"):
        from . import rooms,cn_matrix
        if rooms.current.get().market!="CN":raise ValueError("因子市场不匹配")
        if plan.get("cn_bundle"):
            from .cn_snapshot import tensor
            extra=tensor(panel,plan["cn_factors"],active,plan["cn_bundle"])
        else:
            extra=cn_matrix.tensor(panel,plan["cn_factors"],active)
        x=np.concatenate([x,extra],axis=2)
        names=[*names,*["cn_"+n for n in plan["cn_factors"]]]
        if plan.get("cn_bundle"):
            names.extend("observed_cn_"+n for n in plan["cn_factors"])
    if plan["version"] == V5:
        from .model_temporal import multiscale

        names, x = multiscale(panel, names, x, active)
    return panel, names, x, y
