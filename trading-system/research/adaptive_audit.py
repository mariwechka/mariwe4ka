"""Reconcile stage 27 closed trades and stress-test their recorded entry economics."""
from __future__ import annotations

import argparse
import asyncio
import json
import math
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

import pandas as pd

from research.adaptive_execution import MAKER_SCENARIOS, maker_entry
from research.data import load
from research.experimental_replay import instrument_snapshot
from research.market import round_down


def summary(rows):
    return {
        "closed": len(rows), "gross_mid": sum(row["gross_mid"] for row in rows),
        "net": sum(row["net"] for row in rows), "fees": sum(row["fee"] for row in rows),
        "spread": sum(row["spread_cost"] for row in rows), "extra_slippage": sum(row["extra_slippage"] for row in rows),
        "gross_wins": sum(row["gross_mid"] > 0 for row in rows), "net_wins": sum(row["net"] > 0 for row in rows),
        "gross_win_flipped_by_cost": sum(row["gross_mid"] > 0 >= row["net"] for row in rows),
        "median_hold_lower_hours": float(pd.Series([row["holding_min_ms"] / 3_600_000 for row in rows]).median()),
        "median_hold_upper_hours": float(pd.Series([row["holding_max_ms"] / 3_600_000 for row in rows]).median()),
        "median_turnover": float(pd.Series([row["turnover_24h"] for row in rows]).median()),
        "median_atr": float(pd.Series([row["atr_fraction"] for row in rows]).median()),
        "median_mfe_envelope": float(pd.Series([row["mfe_bound"] for row in rows]).median()),
        "median_mae_envelope": float(pd.Series([row["mae_bound"] for row in rows]).median()),
    }


def group(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[str(row[key])].append(row)
    return {name: summary(subset) for name, subset in sorted(groups.items())}


def maker_stress(rows, books, instruments, scenario):
    """Hold original exits fixed; skip ambiguous first-bar exits and report missed opportunities."""
    comparable = filled = partial = omitted = 0
    net = matched_taker = original_total = 0.0
    flows = defaultdict(list)
    for row in rows:
        entry = row["entry_ms"]
        key = row["symbol"], row["timeframe"], row["market"]
        bars = books[key]
        instrument = instruments[row["symbol"], row["market"]]
        if entry not in bars.index or any(x["bar_ms"] == entry for x in row["exits"]):
            omitted += 1
            continue
        candle = bars.loc[entry]
        side = row["direction"]
        comparable += 1
        original_total += row["net"]
        extreme = candle.low if side > 0 else candle.high
        alternative = maker_entry(row["entry_mid"], extreme, candle.volume * instrument.ct_val,
                                  instrument, row["qty"], scenario, side=side)
        immediate = side * (candle.close / row["entry_mid"] - 1)
        if alternative is None:
            flows["unfilled"].append(immediate)
            continue
        price, qty, fee = alternative
        fraction = qty / row["qty"]
        # Proportionally reuse historical closes with lot rounding. The last exit closes the balance.
        delta = -fee
        left = qty
        for i, exit_fill in enumerate(row["exits"]):
            close_qty = left if i == len(row["exits"]) - 1 else min(left, round_down(exit_fill["qty"] * fraction,
                                                                                   instrument.qty_step))
            delta += close_qty * (side * (exit_fill["price"] - price) - exit_fill["price"] * instrument.taker)
            left -= close_qty
        net += delta
        matched_taker += fraction * row["net"]
        flows["filled"].append(immediate)
        filled += 1
        partial += int(qty < row["qty"] - 1e-12)
    return {"comparable": comparable, "omitted_ambiguous": omitted, "filled": filled, "partial": partial,
            "unfilled": comparable - filled, "net_model": net, "taker_net_comparable": original_total,
            "taker_net_matched_qty": matched_taker,
            "mean_signed_to_entry_bar_close": {key: float(pd.Series(v).mean()) for key, v in flows.items()}}


def audit(data, ledger, reference):
    rows = []
    for name, account in ledger["accounts"].items():
        expected = reference["accounts"][name]["365d_10usd"]
        if len(account["ledger"]) != expected["closed"] or not math.isclose(
                sum(row["net"] for row in account["ledger"]), expected["closed_net"], abs_tol=1e-8):
            raise ValueError(f"Stage 27 replay could not be reconciled for {name}")
        for row in account["ledger"]:
            if not math.isclose(row["gross_mid"] - row["fee"] - row["spread_cost"] - row["extra_slippage"],
                                row["net"], abs_tol=1e-9):
                raise ValueError("Trade gross-to-net reconciliation failed")
            rows.append({"account": name, **row})
    if len(rows) != 423:
        raise ValueError("all 423 baseline trades are required")
    quartiles = {}
    for feature in ("atr_fraction", "turnover_24h"):
        q = pd.qcut([row[feature] for row in rows], 4, labels=False, duplicates="drop")
        quartiles[feature] = group([{**row, "quartile": int(k) + 1} for row, k in zip(rows, q)], "quartile")
    keys = {(row["symbol"], row["timeframe"], row["market"]) for row in rows}
    bars = {key: load(data, *key).set_index("ts") for key in keys}
    instruments = asyncio.run(instrument_snapshot({(symbol, market) for symbol, _, market in keys}))
    return rows, {"total": summary(rows), "by_account": group(rows, "account"), "by_regime": group(rows, "regime"),
                  "by_exit": group(rows, "exit_reason"), "by_direction": group(rows, "direction"),
                  "quartiles_retrospective": quartiles,
                  "maker_instrument_snapshot": [asdict(instruments[key]) for key in sorted(instruments)],
                  "maker_static_exit_sensitivity": {s: maker_stress(rows, bars, instruments, s) for s in MAKER_SCENARIOS}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--trades", type=Path, required=True)
    args = parser.parse_args()
    rows, report = audit(args.data, json.loads(args.ledger.read_text(encoding="utf8")),
                         json.loads(args.reference.read_text(encoding="utf8")))
    pd.DataFrame(rows).to_csv(args.trades, index=False)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf8")
    print(json.dumps(report["total"], ensure_ascii=False), flush=True)
