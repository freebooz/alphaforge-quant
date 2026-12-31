"""Independent artifact and inference replay."""

import numpy as np
import pandas as pd
import torch
from .jobs import ROOT
from .policy import VERSION, GROSS, TARGET
from .validation import coverage, eligibility, economics, apply_verdict
from .data import reopen, HORIZON, load, sessions, symbol_axis
from .models import Forecast
from .evidence import verify, LEGACY
from .research import replay, diagnostic, bootstrap, gate
from .policy import STRATEGIES, COMPARISONS, TAGS, COST_BP, FEE
from . import competition, robustness, learning
from .outcomes import horizon_targets


def transfer_diagnostics(actual, expected):
    """Only permit floating-point roundoff. Counts, flags and decisions stay exact."""
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            transfer_diagnostics(actual[k], v) for k, v in expected.items()
        )
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(
            transfer_diagnostics(a, b) for a, b in zip(actual, expected)
        )
    if isinstance(expected, float):
        return isinstance(actual, (float, np.floating)) and abs(actual - expected) <= 1e-8
    return actual == expected


def transfer_batch(pred, rows):
    """Validate inference portability before replaying the sealed decision inputs.

    An external audit may load a Windows run on Linux. Keep decision boundaries
    exact, and reconstruct diagnostics from the original stored precision.
    This path is never used for admission, worker verification or promotion.
    """
    batch = {}
    maximum = 0.0
    for key, value in pred.items():
        original = rows[key].to_numpy().reshape(value.shape)
        np.testing.assert_allclose(value, original, rtol=0, atol=5e-7, equal_nan=False)
        maximum = max(maximum, float(np.max(np.abs(value - original))))
        if key in {"ensemble", "lightgbm"} or key.endswith("_three"):
            np.testing.assert_array_equal(value, original)
        if key.endswith("_rank") or key in {"tcn", "linear", "rolling"}:
            from scipy.stats import rankdata

            np.testing.assert_array_equal(
                rankdata(value, axis=1), rankdata(original, axis=1)
            )
        if key.endswith("probability"):
            np.testing.assert_array_equal(value >= 0.5, original >= 0.5)
        if key.endswith("return"):
            np.testing.assert_array_equal(np.sign(value), np.sign(original))
        batch[key] = original.astype(value.dtype)
    return batch, maximum


def recheck(rid, *, transfer=False):
    torch.set_num_threads(2)
    report = verify(ROOT, rid)
    raw, _ = reopen(ROOT, report["snapshot"]["snapshot"])
    plan = report["protocol"].get("learning")
    panel, names, x, y = learning.inputs(raw, plan)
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
        if transfer:
            sealed, maximum = transfer_batch(pred, rows)
            print("transfer", model, "max_abs_delta", maximum, flush=True)
        if modern:
            stable = ids[:-HORIZON]
            diagnostic_batch = sealed if transfer else pred
            result = competition.compare_models(
                {k: v[:-HORIZON] for k, v in diagnostic_batch.items()},
                y[stable],
                active[stable],
            )
            recorded = report["models"][j]["contest"]
            if transfer and not transfer_diagnostics(result, recorded):
                raise ValueError("跨平台逐折诊断不一致")
            if not transfer and result != recorded:
                raise ValueError("逐折诊断不一致")
        if active is not None:
            np.testing.assert_array_equal(
                rows.eligible.to_numpy(),
                active[idx, np.tile(np.arange(len(axis) - 1), len(ids))],
            )
        if not legacy:
            verify_prefix(
                raw, dates, ids, x, net, names, pred, active is not None, plan
            )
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
    if transfer:
        if not modern or legacy or not plan:
            raise ValueError("跨平台审计仅支持当前多周期训练协议")
        # Compare live inference to the original execution, including every cent,
        # without substituting archived forecasts or issuing a validation verdict.
        for phase, start, end in (
            ("backtest", first, historical),
            ("paper", historical, len(y)),
        ):
            for strategy in (
                *competition.MODELS,
                *(["incremental"] if phase == "paper" else []),
            ):
                inputs = forecasts
                if strategy == "incremental":
                    inputs = {k: v.copy() for k, v in forecasts.items()}
                    for k, v in pred.items():
                        inputs[k][historical:] = v
                rebuilt = replay(
                    panel,
                    inputs,
                    start,
                    end - 1,
                    strategy,
                    target=TARGET,
                    exposures=True,
                )
                original = load(out / f"{phase}-{strategy}.json")
                for key in (
                    "decisions",
                    "events",
                    "ledger",
                    "nav",
                    "positions",
                    "frozen",
                    "frozen_reason",
                    "reconciled",
                ):
                    if original[key] != rebuilt[key]:
                        raise ValueError(
                            f"跨平台决策账本不一致 {phase} {strategy} {key}"
                        )
        print(
            "transfer audit only",
            rid,
            len(data),
            "predictions, 11 strategy ledgers matched",
            flush=True,
        )
        return
    if plan:
        from .path_feedback import historical_feedback

        paths = historical_feedback(
            out,
            panel,
            cal,
            horizon_targets(panel, active, plan=plan),
            active,
            verify=True,
        )
        if report["paths"] != paths:
            raise ValueError("多周期到期统计不一致")
    if not legacy:
        challenger = {k: v.copy() for k, v in forecasts.items()}
        for k, v in pred.items():
            challenger[k][historical:] = v
        validate_replay(
            out, report, panel, forecasts, challenger, y, first, historical, x, names
        )
    print("reloaded predictions verified", len(data), "matured", matured, flush=True)


def verify_prefix(raw, dates, ids, full, net, names, prediction, pit=False, plan=None):
    """Remove the future, then rebuild and compare inference at two decision times."""
    for j in (0, len(ids) // 2):
        i = int(ids[j])
        partial, columns, part, _ = learning.inputs(raw.loc[raw.date <= dates[i]], plan)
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
            horizon_targets(panel, active, plan=report["protocol"].get("learning")),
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
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run")
    parser.add_argument(
        "--transfer",
        action="store_true",
        help="compare predictions and execution ledgers only, never approval",
    )
    args = parser.parse_args()
    import os
    from . import rooms
    with rooms.activate(rooms.Room("owner",os.getenv("AFQ_RECHECK_MARKET","US"))):
        recheck(args.run, transfer=args.transfer)
