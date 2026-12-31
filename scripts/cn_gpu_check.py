"""Isolated A-share GPU and paper-ledger regression check, not a trading service.

Run from repository root with python -m scripts.cn_gpu_check. Restricted to
the pinned research archive. No live book, unlicensed feeds or model promotion.
"""
import json
import sqlite3
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import duckdb
import numpy as np
import pandas as pd
import torch
from torch import nn

from afq import cn_lab, space_engine

REV = "02f0387a96fc161d5eb8ccb5b0b9a262402d0310"
SYMBOLS = ("000001", "600028", "601318", "601398")
FACTORS = ["return_5d", "return_21d", "return_63d", "return_std_21d", "high_low_21d"]


def load_panel():
    root = Path(".dev/cn-data")
    if "license: mit" not in (root / (REV + "-README.md")).read_text(encoding="utf8").split("---")[1]:
        raise ValueError("review changed dataset license")
    data = duckdb.execute(
        "SELECT * FROM read_parquet(?) WHERE symbol IN (SELECT unnest(?)) "
        "AND day >= '2015-01-01' ORDER BY day",
        [str(root / (REV + ".parquet")), list(SYMBOLS)],
    ).df()
    closes = data.pivot(index="day", columns="symbol", values="close")
    if closes.isna().any().any() or tuple(closes.columns) != SYMBOLS:
        raise ValueError("incomplete fixed research panel")
    features = np.stack([
        cn_lab.features(data[data.symbol == s].reset_index(drop=True))[FACTORS].to_numpy()
        for s in SYMBOLS
    ], axis=1)
    return closes, features


def ledger(prices, signals, first, last):
    # Actual project replay logic against an ephemeral, disconnected book.
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE runtime_system(state); INSERT INTO runtime_system VALUES ('RUNNING');
        CREATE TABLE paper_stop(frozen); INSERT INTO paper_stop VALUES (0);
        CREATE TABLE ws_prices(market,symbol,day,price,lot,source,PRIMARY KEY(market,symbol,day));
        CREATE TABLE ws_spaces(uid,market,portfolio); CREATE TABLE ws_records(uid,market,id,kind,stamp,body);
    """)
    initial = space_engine.INITIAL
    book = dict(cash=initial, equity=initial, positions={}, day="", cap=25)
    db.execute("INSERT INTO ws_spaces VALUES ('test','CN',?)", (json.dumps(book),))
    px = np.rint(prices.values * 10000).astype(np.int64)
    days = prices.index.tolist()
    db.executemany("INSERT INTO ws_prices VALUES ('CN',?,?,?,100,?)", (
        (s, days[i], int(px[i, j]), "ellendan/a-share-prices@" + REV[:12])
        for i in range(first, last + 1) for j, s in enumerate(SYMBOLS)
    ))
    nav = [initial]
    cash = initial
    events = []
    for i in range(first, last - 5, 6):
        j = int(signals[i])
        lots = int(cash // 5 // (100 * px[i, j]))
        if not lots:
            continue
        for side, at in (("buy", i), ("sell", i + 5)):
            order = dict(symbol=SYMBOLS[j], lots=lots, side=side, day=days[at])
            obj = SimpleNamespace(symbol=order["symbol"], lots=lots, side=side,
                                  day=date.fromisoformat(days[at]), model_dump=lambda **_: order)
            key = space_engine.replay(db, ("test", "CN"), {"portfolio": json.dumps(book)}, obj)
            event = json.loads(db.execute("SELECT body FROM ws_records WHERE id=?", (key,)).fetchone()[0])
            book = json.loads(db.execute("SELECT portfolio FROM ws_spaces").fetchone()[0])
            amount = int(px[at + 1, j]) * lots * 100
            fee = (amount + 999) // 1000
            cash += (amount if side == "sell" else -amount) - fee
            if event["fill"] != days[at + 1] or cash != book["cash"] or event["fee"] != fee:
                raise ValueError("settlement mismatch")
            events.append(event)
            if side == "buy":
                nav.extend((cash + lots * 100 * px[i + 1:i + 6, j]).tolist())
            else:
                nav.append(cash)
                if book["equity"] != cash or any(book["positions"].values()):
                    raise ValueError("position mismatch")
    db.close()
    return dict(start=days[first], end=days[last], fills=len(events), net=cash / initial - 1,
                drawdown=float(1 - np.min(nav / np.maximum.accumulate(nav))), events=events)


def main():
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA required")
    out = Path(".dev/cn-open/gpu") / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True)
    prices, x = load_panel()
    # Signal at D close, fill D+1 close, liquidate D+6 close. Purge every split.
    y = (prices.shift(-6) / prices.shift(-1) - 1).to_numpy()
    dates = prices.index
    train, valid, test, hold = [int(dates.searchsorted(s)) for s in
                                ("2016-01-01", "2022-01-01", "2023-01-01", "2025-01-01")]
    fit = x[train:valid - 6]
    z = (x - fit.mean((0, 1))) / fit.std((0, 1))
    if not np.isfinite(z[train:]).all():
        raise ValueError("nonfinite features")
    torch.manual_seed(42)
    device = "cuda"
    inputs = torch.tensor(z, dtype=torch.float32, device=device)
    target = torch.tensor(y > 0, dtype=torch.float32, device=device)
    model = nn.Sequential(nn.Linear(len(FACTORS), 32), nn.SiLU(), nn.Linear(32, 1)).to(device)
    optim = torch.optim.AdamW(model.parameters(), lr=0.005)
    loss = nn.BCEWithLogitsLoss()
    best = float("inf")
    for epoch in range(60):
        optim.zero_grad()
        pred = model(inputs[train:valid - 6]).squeeze(-1)
        cost = loss(pred, target[train:valid - 6])
        cost.backward()
        optim.step()
        with torch.no_grad():
            score = loss(model(inputs[valid:test - 6]).squeeze(-1), target[valid:test - 6]).item()
        if score < best:
            best, chosen = score, epoch + 1
            torch.save(model.state_dict(), out / "weights.pt")
    model.load_state_dict(torch.load(out / "weights.pt", weights_only=True))
    with torch.no_grad():
        p = model(inputs[train:]).squeeze(-1).sigmoid().cpu().numpy()
    if not np.isfinite(p).all():
        raise ValueError("nonfinite prediction")
    signals = np.r_[np.zeros(train, dtype=int), p.argmax(1)]
    result = dict(gpu=torch.cuda.get_device_name(), source=REV, symbols=SYMBOLS, epoch=chosen,
                  features=FACTORS, mean=fit.mean((0, 1)).tolist(), std=fit.std((0, 1)).tolist(),
                  samples=fit.shape[0] * fit.shape[1], validation_loss=best)
    for name, a, b in (("backtest", test, hold - 1), ("paper", hold, len(prices) - 1)):
        report = ledger(prices, signals, a, b)
        subset = p[a - train:b - 5 - train]
        report["accuracy"] = float(((subset > 0.5) == (y[a:b - 5] > 0)).mean())
        report["up"] = float((subset > 0.5).mean())
        # Equal allocation to four independent, otherwise identical single-name sleeves.
        report["control"] = float(np.mean([
            ledger(prices, np.full(len(prices), j), a, b)["net"] for j in range(len(SYMBOLS))
        ]))
        (out / (name + ".json")).write_text(json.dumps(report.pop("events")))
        result[name] = report
    (out / "summary.json").write_text(json.dumps(result, indent=2))
    print(out, result)


if __name__ == "__main__":
    main()
