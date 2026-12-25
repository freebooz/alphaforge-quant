"""Independent artifact and inference replay."""

import sys
import numpy as np
import pandas as pd
import torch
from .jobs import ROOT
from .policy import VERSION, GROSS, TARGET
from .validation import coverage, eligibility, economics, apply_verdict
from .data import features, reopen, HORIZON, load, sessions, symbol_axis
from .models import Forecast
from .evidence import verify, LEGACY
from .research import replay, diagnostic, bootstrap, gate
from .policy import STRATEGIES, COMPARISONS, TAGS, COST_BP, FEE
from . import competition, robustness
from .outcomes import horizon_targets


def recheck(rid):
    torch.set_num_threads(2)
    report = verify(ROOT, rid)
    raw, _ = reopen(ROOT, report["snapshot"]["snapshot"])
    panel, names, x, y = features(raw)
    out = ROOT / "runs" / rid
    axis = symbol_axis(raw.symbol.unique())
    dates = panel["close"].index
    protocol = report["protocol"]
    legacy = protocol["version"] == LEGACY
    active = eligibility(panel) if protocol["version"] == VERSION else None
    if names != protocol["names"]:
        raise ValueError("特征版本不一致")
    frame = pd.read_parquet(out / "features.parquet").set_index(["date", "symbol"])
    expected = pd.MultiIndex.from_product([dates, axis[:-1]], names=["date", "symbol"])
    if not frame.index.equals(expected) or list(frame.columns) != names:
        raise ValueError("特征键或顺序错误")
    np.testing.assert_allclose(
        x.reshape(-1, len(names)), frame.to_numpy(), equal_nan=True
    )
    data = pd.read_parquet(out / "predictions.parquet")
    labels = pd.read_parquet(out / "outcomes.parquet").set_index("id")
    if not labels.index.is_unique:
        raise ValueError("重复到期记录")
    first, historical = len(dates) - 882, len(dates) - 126
    cal = sessions(dates[0], dates[-1])
    ready = (cal.close + pd.Timedelta(minutes=5)).map(lambda t: t.isoformat())
    models = TAGS[:-1] if legacy else TAGS
    if data.id.duplicated().any() or set(data.model) != set(models):
        raise ValueError("重复记录或缺失模型")
    forecasts = {"momentum": x[:, :, names.index("momentum_skip")]}
    modern = protocol.get("competition") == competition.PROTOCOL
    if modern:
        forecasts = competition.baselines(x, names, protocol["seed"])
    matured = 0
    for j, model in enumerate(models):
        a = first + 252 * j if j < 3 else historical
        end = a + 252 if j < 3 else len(dates)
        ids = np.arange(a, end)
        idx = np.repeat(ids, len(axis) - 1)
        syms = np.tile(axis[:-1], len(ids))
        rows = data[data.model == model].sort_values(["decision", "symbol"])
        suffix = "-incremental" if model == "incremental" else ""
        ids_text = [f"{rid}-{dates[i].date()}-{s}{suffix}" for i, s in zip(idx, syms)]
        if (
            rows.id.tolist() != ids_text
            or rows.symbol.tolist() != syms.tolist()
            or rows.decision.tolist() != dates[idx].strftime("%Y-%m-%d").tolist()
            or rows.as_of.tolist() != ready.iloc[idx].tolist()
            or not (rows.snapshot == protocol["snapshot"]).all()
            or not (rows.horizon == HORIZON).all()
            or not (
                rows.environment == ("historical" if j < 3 else "paper-replay")
            ).all()
        ):
            raise ValueError("原始预测键、时点或样本量不一致")
        net = Forecast.reload(out / "models" / model, names, None if legacy else axis)
        pred = net.predict(x, ids, names, active=active)
        if modern:
            stable = ids[:-HORIZON]
            result = competition.compare_models(
                {k: v[:-HORIZON] for k, v in pred.items()}, y[stable], active[stable]
            )
            if result != report["models"][j]["contest"]:
                raise ValueError("逐折诊断不一致")
        if active is not None:
            np.testing.assert_array_equal(
                rows.eligible.to_numpy(),
                active[idx, np.tile(np.arange(len(axis) - 1), len(ids))],
            )
        if not legacy:
            verify_prefix(raw, dates, ids, x, net, names, pred, active is not None)
        for k, values in pred.items():
            np.testing.assert_allclose(
                values.ravel(), rows[k].to_numpy(), atol=1e-6, rtol=1e-5
            )
            if model != "incremental":
                if k not in forecasts:
                    forecasts[k] = np.full(y.shape, np.nan)
                forecasts[k][ids] = values
        mask = idx + HORIZON < len(dates)
        actual = labels.loc[rows.id.to_numpy()[mask]]
        truth = y[ids].ravel()[mask]
        np.testing.assert_allclose(actual.observed_return, truth)
        np.testing.assert_allclose(
            actual.error, truth - rows.expected_return.to_numpy()[mask], atol=1e-7
        )
        if (
            actual.entry.tolist() != dates[idx[mask] + 1].strftime("%Y-%m-%d").tolist()
            or actual.exit.tolist()
            != dates[idx[mask] + HORIZON].strftime("%Y-%m-%d").tolist()
            or actual.ready_at.tolist() != ready.iloc[idx[mask] + HORIZON].tolist()
        ):
            raise ValueError("到期结果日期不一致")
        matured += int(mask.sum())
    if (
        matured != len(labels)
        or matured != report["actuals"] + report.get("incremental_actuals", 0)
        or len(data) - matured
        != report["pending"] + report.get("incremental_pending", 0)
    ):
        raise ValueError("到期统计不一致")
    if not legacy:
        challenger = {k: v.copy() for k, v in forecasts.items()}
        for k, v in pred.items():
            challenger[k][historical:] = v
        validate_replay(
            out, report, panel, forecasts, challenger, y, first, historical, x, names
        )
    print("reloaded predictions verified", len(data), "matured", matured, flush=True)


def verify_prefix(raw, dates, ids, full, net, names, prediction, pit=False):
    """Remove the future, then rebuild and compare inference at two decision times."""
    for j in (0, len(ids) // 2):
        i = int(ids[j])
        partial, columns, part, _ = features(raw.loc[raw.date <= dates[i]])
        if names != columns or len(part) != i + 1:
            raise ValueError("截断数据后特征键发生变化")
        np.testing.assert_allclose(
            part, full[: i + 1], equal_nan=True, rtol=1e-6, atol=1e-7
        )
        recalculated = net.predict(
            part, np.array([i]), columns, active=eligibility(partial) if pit else None
        )
        for k, values in recalculated.items():
            np.testing.assert_allclose(
                values[0], prediction[k][j], rtol=1e-5, atol=1e-6
            )


def validate_replay(
    out, report, panel, forecast, challenger, y, first, historical, x, names
):
    runs = {}
    paper = {}
    pit = report["protocol"]["version"] == VERSION
    target = TARGET if pit else GROSS
    active = eligibility(panel) if pit else None
    modern = report["protocol"].get("competition") == competition.PROTOCOL
    strategies = COMPARISONS if modern else STRATEGIES
    for phase, a, b in [("backtest", first, historical), ("paper", historical, len(y))]:
        if (
            report[phase]["dates"]
            != panel["close"].index[a:b].strftime("%Y-%m-%d").tolist()
        ):
            raise ValueError("回测日期不一致")
        for strategy in (*strategies, *(["incremental"] if phase == "paper" else [])):
            pred = challenger if strategy == "incremental" else forecast
            rebuilt = replay(
                panel, pred, a, b - 1, strategy, target=target, exposures=modern
            )
            if load(out / f"{phase}-{strategy}.json") != rebuilt:
                raise ValueError(f"逐日账本重放不一致 {phase} {strategy}")
            if phase == "backtest":
                runs[strategy] = rebuilt
            else:
                paper[strategy] = rebuilt
    for mult in (2, 3):
        metrics = replay(
            panel,
            forecast,
            first,
            historical - 1,
            "ensemble",
            COST_BP * mult,
            FEE * mult,
            target=target,
        )["metrics"]
        if metrics != report["stress"][str(mult)]:
            raise ValueError("压力测试不一致")
    band = bootstrap(runs["ensemble"]["nav"], runs["equal"]["nav"])
    test = slice(first, historical - HORIZON)
    diag = diagnostic(
        {k: v[test] for k, v in forecast.items()},
        y[test],
        active[test] if pit else None,
    )
    expected = gate(
        band["excess"],
        band["low"],
        runs["ensemble"]["metrics"]["max_drawdown"],
        0,
        True,
        diag["direction_ok"],
    )
    if pit:
        audit = economics(
            panel,
            forecast,
            first,
            historical,
            runs,
            paper,
            active,
            y,
            execution_checks=report["protocol"].get("execution_checks", False),
            annual_cost_usd=report["protocol"].get("annual_cost_usd"),
        )
        if (
            audit != report.get("validation")
            or coverage(active, first, historical) != report.get("coverage")
            or report["protocol"]["target_exposure"] != TARGET
        ):
            raise ValueError("资格、成本或验证证据不一致")
        expected = apply_verdict(expected, audit)
    if modern:
        card = load(out / "models" / "fold-1" / "model.json")["comparison"]
        stats = competition.diagnostics(
            forecast,
            challenger,
            x,
            y,
            active,
            names,
            first,
            historical,
            horizon_targets(panel, active),
            card,
        )
        contest = competition.conclude(
            stats,
            report["models"],
            paper,
            report["protocol"]["annual_cost_usd"],
            robustness.stress(panel, forecast, first, historical, runs, lambda: None),
        )
        from . import conditional

        expected = competition.veto(expected, contest)
        if conditional.registered(report["protocol"], expected):
            contest["followup"] = conditional.automatic(
                out, panel, x, y, names, active, verify=True
            )
        if contest != report["competition"]:
            raise ValueError("模型对照或容量证据不一致")
    if (
        band != report["interval"]
        or diag != report["diagnostics"]
        or expected != report["gate"]
    ):
        raise ValueError("诊断或准入结论不一致")


if __name__ == "__main__":
    recheck(sys.argv[1])
