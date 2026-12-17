"""Prospective, virtual-only comparison of capital under existing ec43 entry and R1 sizing."""
from contextlib import closing
import json
import math
import os
from pathlib import Path
import sqlite3
import sys

from research.predictive import ec42, ec43agent
from research.predictive import ec43entry as entry, ecsim42 as sim
from research.predictive.experiment46_1 import CHECKPOINTS, HOUR, PERIOD, now_ms, when
from research.predictive.protocol42 import digest as ec42_digest
from research.predictive.protocol43 import digest as ec43_digest

CAPITALS = (10, 17, 20, 30, 50, 100, 200)
RATE = 1.70
GROWTH = (10, 25, 50, 100)
SCENARIOS = entry.SCENARIOS
FORMAT = "46.2-v1"


def rules():
    return {"version": FORMAT, "capitals_azn": list(CAPITALS), "azn_per_usdt": RATE, "hours": 72,
            "period_ms": PERIOD, "virtual_only": True, "risk": sim.R1, "minimum_usdt": sim.MIN_STAKE,
            "fees": {name: sim.FEES[name] for name in SCENARIOS},
            "sources": {"ec42": ec42_digest(), "ec43": ec43_digest()},
            "selection": "one live shared contract per slot, highest native worst-fee conservative edge, contract ID tie-break",
            "sizing": "Dynamic Stake 3.0, cash and aggregate worst-case drawdown headroom, full fill in all fee scenarios",
            "max_signal_age_ms": 15000, "min_seconds_to_averaging": 5, "max_settlement_wait_ms": 6 * HOUR}


def connection(path):
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)


def journal(panel):
    return panel / "experiment46_2.sqlite3"


def new_account(azn):
    base = azn / RATE
    return {"initial_azn": azn, "initial_usdt": base, "cash": base, "peak": base, "drawdown": 0.,
            "positions": {}, "holds": {}, "trades": 0, "settled": 0, "wins": 0, "losses": 0,
            "void": 0, "gain": 0., "loss": 0., "fees": 0., "stake_sum": 0.,
            "first_entry": None, "first_profit": None, "growth": {}, "min_entry_capital": None,
            "settlement_net_by_fee": {key: 0. for key in SCENARIOS}}


def initialize(panel, stamp):
    with closing(sqlite3.connect(journal(panel))) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS run (id INTEGER PRIMARY KEY CHECK(id=1), config TEXT NOT NULL, state TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS slots (slot INTEGER PRIMARY KEY, stamp INTEGER NOT NULL, record TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS reports (hour INTEGER PRIMARY KEY, record TEXT NOT NULL);
        """)
        state = {"start": stamp, "accounts": [new_account(azn) for azn in CAPITALS], "observed": 0,
                 "last_slot": -1, "gap": None, "events": {}, "minima": {},
                 "data_errors": 0, "finalized_at": None}
        db.execute("INSERT OR IGNORE INTO run VALUES(1,?,?)", (json.dumps(rules()), json.dumps(state)))


def market_candidate(data, stamp):
    candidates, index_inputs = [], {}
    thin_book = False
    with closing(connection(data / "stage41-events.sqlite3")) as markets:
        live_markets = markets.execute(
            "SELECT inst,series,exp_ms,strike FROM markets "
            "WHERE state='live' AND exp_ms>? AND exp_ms<=? AND strike>0 AND NOT disputed",
            (stamp + 35000, stamp + 900000)).fetchall()
    with closing(connection(data / "stage42-ws.sqlite3")) as ws:
        for inst, series, expiry, strike in live_markets:
            asset = series.split("-", 1)[0]
            kind = series.rsplit("-", 1)[-1]
            seconds = {"5MIN": 30, "15MIN": 60}.get(kind)
            if seconds is None or asset not in ec42.SYMBOLS:
                continue
            duration = 300 if kind == "5MIN" else 900
            if not (expiry - duration * 1000 + 10000 <= stamp < expiry - (seconds + 5) * 1000):
                continue
            quote = ws.execute("SELECT recv_ms,bids,asks FROM books WHERE inst=? AND recv_ms<=? "
                               "ORDER BY recv_ms DESC LIMIT 1", (inst, stamp)).fetchone()
            if not quote:
                continue
            quoted_at, bids, asks = quote
            live = ws.execute("SELECT 1 FROM sessions WHERE connect_ms<=? AND alive_ms>=? LIMIT 1",
                              (quoted_at, stamp - sim.QUOTE_MAX_AGE_MS)).fetchone()
            if not live and stamp - quoted_at > sim.QUOTE_MAX_AGE_MS:
                continue
            if asset not in index_inputs:
                index_inputs[asset] = ec43agent.index_feats_live(ws, asset, stamp, None)
            inputs = index_inputs[asset]
            if inputs is None:
                continue
            index_price, variance, _ = inputs
            if not math.isfinite(variance) or variance <= 0:
                continue
            offset = expiry // 1000 - seconds - (stamp // 1000 - 1)
            z = math.log(index_price / strike) / math.sqrt(variance * ec42.var_units(offset, seconds))
            p = .5 * math.erfc(-z / math.sqrt(2.))
            book = {"recv_ms": quoted_at, "bids": json.loads(bids), "asks": json.loads(asks), "current": bool(live)}
            verdict = entry.evaluate(p, book, (expiry - stamp) / 1000, 10., 10.)
            if not verdict.get("best"):
                thin_book = True
                continue
            candidates.append({"inst": inst, "asset": asset, "series": series,
                               "signal_ms": stamp, "expiry_ms": expiry, "p_up": p, "side": verdict["side"],
                               "index_price": float(index_price), "strike": strike, "index_variance": float(variance),
                               "p": verdict["best"]["p"], "p_low": verdict["best"]["p_low"],
                               "edge": verdict["best"]["worst_ev_conservative"], "book": book})
    if not candidates and thin_book:
        return {"unavailable": "book too thin for 1 USDT"}
    return min(candidates, key=lambda x: (-x["edge"], x["inst"]), default=None)


def capital_floor(p, cost, uncertainty=0.):
    if cost is None or not 0 < cost < 1 or p <= cost:
        return None
    fraction = min(sim.R1["max_stake"], .5 * (p - cost) / (1 - cost) * (1 - uncertainty))
    return math.ceil(sim.MIN_STAKE / fraction * 100) / 100 if fraction > 0 else None


def diagnostic_floors(candidate):
    levels = sim.side_levels(candidate["book"], candidate["side"])
    if not levels:
        return {}
    ask = levels[0][0]
    p, p_low = candidate["p"], candidate["p_low"]
    result = {"dynamic_at_best_quote": capital_floor(p, ask),
              "with_model_uncertainty": capital_floor(p_low, ask, entry.SE / .10)}
    limited = [(px, size) for px, size in levels if px <= entry.max_price(p_low)]
    costs = [sim.all_in_cost(limited, sim.MIN_STAKE, sc) for sc in SCENARIOS]
    if (candidate["edge"] >= entry.EDGE and all(c is not None for c in costs)
            and sum(px * size for px, size in limited) * sim.PROTOCOL["stake_2"]["caps"]["max_book_share"] >= sim.MIN_STAKE):
        result["with_fees_and_book"] = capital_floor(p_low, max(costs), entry.SE / .10)
    return result


def exposed(account):
    return sum(p["fills"]["primary"]["spent"] for p in account["positions"].values())


def equity(account):
    return account["cash"] + exposed(account)


def hold(account, reason):
    account["holds"][reason] = account["holds"].get(reason, 0) + 1
    return {"action": "HOLD", "reason": reason}


def try_entry(account, candidate, stamp, seen):
    balance = equity(account)
    if (balance + 1e-9) * sim.R1["max_stake"] < sim.MIN_STAKE:
        return hold(account, "R1_cap_below_minimum")
    if not candidate:
        return hold(account, "data_or_executable_quote_unavailable")
    if candidate.get("unavailable"):
        return hold(account, candidate["unavailable"])
    inst = candidate["inst"]
    if inst in seen:
        return hold(account, "already_entered_contract")
    exposure = exposed(account)
    same_asset = sum(p["asset"] == candidate["asset"] for p in account["positions"].values())
    verdict = entry.evaluate(candidate["p_up"], candidate["book"], (candidate["expiry_ms"] - stamp) / 1000,
                             balance, account["peak"], exposure, same_asset)
    if verdict["action"] != "ENTER":
        return hold(account, entry.reason_key(verdict["reasons"][0]))
    room = balance - account["peak"] * (1 - sim.R1["dd_stop"]) - exposure
    stake = math.floor(min(verdict["stake"], account["cash"], room) * 100 + 1e-9) / 100
    if stake < sim.MIN_STAKE:
        return hold(account, "cash_or_drawdown_headroom_below_minimum")
    limit = entry.max_price(candidate["p_low"])
    book, side = candidate["book"], candidate["side"]
    fills = {sc: sim.execute(book, side, stake, stamp, None, sc, limit) for sc in SCENARIOS}
    metrics = entry.side_metrics(candidate["p"], [(px, size) for px, size in sim.side_levels(book, side) if px <= limit],
                                 stake, (candidate["expiry_ms"] - stamp) / 1000)
    if (any(f["status"] != "FILLED" or f["spent"] < sim.MIN_STAKE - 1e-6 for f in fills.values())
            or not metrics["fills"] or metrics["worst_ev_conservative"] < entry.EDGE):
        return hold(account, "stake_not_executable_in_all_fee_scenarios")
    primary = fills["primary"]
    account["cash"] -= primary["spent"]
    account["trades"] += 1
    account["stake_sum"] += primary["spent"]
    account["first_entry"] = account["first_entry"] or stamp
    minimum = account["min_entry_capital"]
    account["min_entry_capital"] = balance if minimum is None else min(minimum, balance)
    account["positions"][inst] = {"asset": candidate["asset"], "side": side, "entered": stamp,
                                  "expiry": candidate["expiry_ms"], "fills": fills}
    return {"action": "ENTER", "stake": stake, "balance_before": balance, "fills": fills, "side": side}


def settlement_fees(fill, won, scenario):
    # The provisional taker schedule is nonlinear by share price. The entry fee is supplied from the executed ladder.
    return fill["taker_fee"] + (fill["shares"] * sim.FEES[scenario]["settlement_fee"] if won else 0.)


def entry_fee(book, side, stake, scenario, limit):
    remaining, fees = stake, 0.
    for price, size in sim.side_levels(book, side):
        if price > limit:
            break
        fee = sim.fee_per_share(price, scenario)
        shares = min(size, remaining / (price + fee))
        if shares <= 0:
            break
        remaining -= shares * (price + fee)
        fees += shares * fee
    return fees


def settle(state, markets, stamp):
    rows = {}
    for inst in {inst for a in state["accounts"] for inst, p in a["positions"].items() if p["expiry"] <= stamp}:
        rows[inst] = markets.execute("SELECT outcome,state,disputed,settle FROM markets WHERE inst=?", (inst,)).fetchone()
    records = []
    for account in state["accounts"]:
        for inst, position in list(account["positions"].items()):
            outcome = rows.get(inst)
            if outcome and outcome[2]:
                continue
            if outcome and outcome[1] == "expired" and outcome[0] in ("1", "2"):
                won = (position["side"] == "UP") == (outcome[0] == "1")
            elif stamp - position["entered"] >= 6 * HOUR:
                won = None
            else:
                continue
            fills = position["fills"]
            primary = fills["primary"]
            for scenario, fill in fills.items():
                net = 0. if won is None else sim.payoff(fill["shares"], fill["spent"], won, scenario)
                account["settlement_net_by_fee"][scenario] += net
            net = 0. if won is None else sim.payoff(primary["shares"], primary["spent"], won)
            before = equity(account)
            account["cash"] += primary["spent"] + net
            del account["positions"][inst]
            account["void"] += won is None
            if won is not None:
                account["settled"] += 1
                account["wins"] += won
                account["losses"] += not won
                account["gain"] += max(net, 0.)
                account["loss"] += max(-net, 0.)
                account["fees"] += settlement_fees(primary, won, "primary")
                state["events"][inst]["decisive"] = True
            balance = equity(account)
            account["peak"] = max(account["peak"], balance)
            account["drawdown"] = max(account["drawdown"], 1 - balance / account["peak"])
            if balance > account["initial_usdt"] + 1e-8:
                account["first_profit"] = account["first_profit"] or stamp
            for pct in GROWTH:
                if balance >= account["initial_usdt"] * (1 + pct / 100) - 1e-8:
                    account["growth"].setdefault(str(pct), stamp)
            records.append({"azn": account["initial_azn"], "inst": inst, "settled_ms": stamp, "won": won, "net": net,
                            "settlement_price": outcome[3] if won is not None else None,
                            "balance_before": before, "balance_after": balance,
                            "fees": settlement_fees(primary, won, "primary") if won is not None else 0.})
    return records


def report(state, cutoff):
    start = state["start"]
    accounts = []
    for a in state["accounts"]:
        balance = equity(a)
        out = {k: a[k] for k in ("initial_azn", "initial_usdt", "cash", "trades", "settled", "wins", "losses",
                                 "void", "drawdown", "fees", "holds", "first_entry", "first_profit", "growth",
                                 "min_entry_capital", "settlement_net_by_fee")}
        out.update(balance_usdt=balance, balance_azn=balance * RATE, open_positions=len(a["positions"]),
                   net_usdt=balance - a["initial_usdt"], net_return=balance / a["initial_usdt"] - 1 if a["settled"] else None,
                   win_rate=a["wins"] / a["settled"] if a["settled"] else None,
                   profit_factor=a["gain"] / a["loss"] if a["loss"] else None,
                   average_stake=a["stake_sum"] / a["trades"] if a["trades"] else None)
        out["fees"] += sum(p["fills"]["primary"]["taker_fee"] for p in a["positions"].values())
        accounts.append(out)
    return {"cutoff": when(cutoff), "start": when(start), "end": when(start + 72 * HOUR),
            "expected_slots": max(0, (cutoff - start + PERIOD - 1) // PERIOD), "observed_slots": state["observed"],
            "data_errors": state["data_errors"], "last_data_error": state.get("last_data_error"),
            "latest_gap": state["gap"], "accounts": accounts,
            "distinct_contracts_entered": len(state["events"]),
            "distinct_decisive_contracts": sum(x["decisive"] for x in state["events"].values()),
            "minimum_capital": {"R1": sim.MIN_STAKE / sim.R1["max_stake"], **state["minima"]}}


def step(panel, data, stamp, verify_clock=True):
    if not journal(panel).exists():
        return None
    with closing(sqlite3.connect(journal(panel), timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        registered, stored = db.execute("SELECT config,state FROM run WHERE id=1").fetchone()
        if json.loads(registered) != rules():
            raise RuntimeError("experiment rules differ from registered settings")
        state = json.loads(stored)
        start = state["start"]
        end = start + 72 * HOUR
        cutoff = min(stamp, end)
        slot = (stamp - start) // PERIOD
        if not state["finalized_at"]:
            missed = ((slot if stamp < end else 72 * HOUR // PERIOD) - state["last_slot"] - 1)
            if missed >= 2:
                state["gap"] = {"first_slot": state["last_slot"] + 1, "missed_slots": missed, "observed_at": when(stamp)}
            for h in CHECKPOINTS:
                edge = start + h * HOUR
                if stamp >= edge and not db.execute("SELECT 1 FROM reports WHERE hour=?", (h,)).fetchone():
                    db.execute("INSERT INTO reports VALUES(?,?)", (h, json.dumps({"hour": h, **report(state, edge)})))
            try:
                if any(a["positions"] for a in state["accounts"]):
                    with closing(connection(data / "stage41-events.sqlite3")) as markets:
                        settlements = settle(state, markets, stamp)
                    if settlements:
                        db.execute("CREATE TABLE IF NOT EXISTS settlements (stamp INTEGER NOT NULL, record TEXT NOT NULL)")
                        db.execute("INSERT INTO settlements VALUES(?,?)", (stamp, json.dumps(settlements)))
            except sqlite3.Error:
                pass  # Existing positions remain reserved if the market archive is temporarily unavailable.
            if start <= stamp < end and slot > state["last_slot"]:
                started = time_budget(stamp)
                try:
                    candidate = market_candidate(data, stamp)
                except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
                    state["data_errors"] += 1
                    state["last_data_error"] = {"at": when(stamp), "reason": repr(exc)[:240]}
                    candidate = None
                if verify_clock and (time_budget(stamp) or started):
                    candidate = {"unavailable": "market_snapshot_deadline_exceeded"}
                if candidate and "unavailable" not in candidate:
                    for key, value in diagnostic_floors(candidate).items():
                        if value is not None:
                            state["minima"][key] = min(value, state["minima"].get(key, value))
                actions = []
                for account in state["accounts"]:
                    seen = {inst for inst, event in state["events"].items() if account["initial_azn"] in event["accounts"]}
                    action = try_entry(account, candidate, stamp, seen)
                    if action["action"] == "ENTER":
                        inst = candidate["inst"]
                        position = account["positions"][inst]
                        for sc, f in position["fills"].items():
                            f["taker_fee"] = entry_fee(candidate["book"], position["side"], action["stake"],
                                                       sc, entry.max_price(candidate["p_low"]))
                        event = state["events"].setdefault(inst, {"accounts": [], "decisive": False})
                        event["accounts"].append(account["initial_azn"])
                        value = action["balance_before"]
                        state["minima"]["observed_entry"] = min(value, state["minima"].get("observed_entry", value))
                    actions.append({"azn": account["initial_azn"], **action})
                db.execute("INSERT INTO slots VALUES(?,?,?)", (slot, stamp, json.dumps({"signal": candidate, "actions": actions})))
                state["observed"] += 1
                state["last_slot"] = slot
                cutoff = min(stamp + 1, end)
            if stamp >= end and not any(a["positions"] for a in state["accounts"]):
                state["finalized_at"] = stamp
            db.execute("UPDATE run SET state=? WHERE id=1", (json.dumps(state),))
        return {"active": not state["finalized_at"], "entries_open": stamp < end, "observed_at": when(stamp),
                "finalized_at": when(state["finalized_at"]) if state["finalized_at"] else None,
                "rules": json.loads(registered), **report(state, cutoff),
                "checkpoints": [json.loads(record) for (record,) in db.execute("SELECT record FROM reports ORDER BY hour")]}


def time_budget(stamp):
    return now_ms() - stamp > 5000


if __name__ == "__main__":
    panel = Path(os.environ.get("ATS_EXPERIMENT_DIR", "/app/data")).resolve()
    data = Path(os.environ.get("ATS_RESEARCH_DIR", "/data")).resolve()
    stamp = now_ms()
    if sys.argv[1:] == ["start"]:
        initialize(panel, stamp)
    result = step(panel, data, stamp)
    if result is not None:
        print(json.dumps(result, allow_nan=False))
