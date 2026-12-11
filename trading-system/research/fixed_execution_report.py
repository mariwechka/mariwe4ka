"""Read-only analysis of execution, settlement control and calibration coverage."""
from collections import defaultdict
import random

from research.fixed_adaptive import VERSION
from research.fixed_adaptive_eval import BLOCK, CLASS, DAY, MATURE, read_cohort
from research.fixed_adaptive_paper import ACCOUNTS, SETTLEMENT_CONTROL
from research.fixed_lab_signals import HORIZONS_MIN


def _interval(blocks):
    """A descriptive 95% block bootstrap on half-hour groups, one exposure per account/expiry."""
    rows = list(blocks.values())
    if len(rows) < 20:
        return None
    rng = random.Random(37)
    rates = []
    for _ in range(1000):
        sample = rng.choices(rows, k=len(rows))
        rates.append(sum(x[0] for x in sample) / sum(x[1] for x in sample))
    rates.sort()
    return [rates[25], rates[974]]


def execution_report(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='lab_execution_decisions'").fetchone():
        return {}
    grouped = defaultdict(list)
    for row in db.execute("""SELECT b.account,b.state,b.pnl,b.symbol,b.expires_ms,b.regime,b.minutes,
                              b.outcome,b.entry_ms,b.decision_ms,b.entry,b.reference,b.direction,
                              s.outcome AS shadow_outcome,c.outcome AS control_outcome,c.pnl AS control_pnl
                           FROM lab_bets b JOIN lab_accounts a ON b.account=a.id
                           LEFT JOIN lab_forecasts s ON (s.symbol,s.issued_ms,s.minutes)=(b.symbol,b.decision_ms,b.minutes)
                           LEFT JOIN lab_execution_control c ON c.bet_id=b.id
                           WHERE a.strategy='adaptive_execution' ORDER BY b.id"""):
        grouped[row["account"]].append(dict(row))
    result = {}
    for account in ACCOUNTS:
        decisions = {r["status"]: r["n"] for r in db.execute(
            "SELECT status,count(*) AS n FROM lab_execution_decisions WHERE account=? GROUP BY status", (account,))}
        rows = grouped[account]
        closed = [b for b in rows if b["state"] == "closed"]
        blocks = defaultdict(lambda: [0, 0])
        seen = set()
        delay = defaultdict(lambda: {"n": 0, "wins": 0, "losses": 0, "net": 0, "mean_move_bps": 0.})
        by_market = defaultdict(lambda: {"bets": 0, "wins": 0, "losses": 0, "void": 0, "net": 0})
        paired = {"n": 0, "changed_directional_outcome": 0, "shadow_wins": 0, "execution_wins": 0}
        control = {"protocol": SETTLEMENT_CONTROL, "available": 0, "void": 0, "recovered_primary_void": 0,
                   "different_outcome": 0, "counterfactual_net": 0}
        for b in closed:
            key = (b["symbol"], b["expires_ms"])
            if b["pnl"] and key not in seen:
                seen.add(key)
                block = blocks[b["expires_ms"] // BLOCK]
                block[0] += b["pnl"] > 0
                block[1] += 1
            for dimension, value in (("asset", b["symbol"]), ("regime", b["regime"]), ("minutes", b["minutes"])):
                cell = by_market[f"{dimension}:{value}"]
                cell["bets"] += 1
                cell["wins"] += b["pnl"] > 0
                cell["losses"] += b["pnl"] < 0
                cell["void"] += b["outcome"] == "VOID"
                cell["net"] += b["pnl"]
            lag = b["entry_ms"] - b["decision_ms"]
            cell = delay["100–499 ms" if lag < 500 else "500–999 ms" if lag < 1000 else "1000–1800 ms"]
            cell["n"] += 1
            cell["wins"] += b["pnl"] > 0
            cell["losses"] += b["pnl"] < 0
            cell["net"] += b["pnl"]
            cell["mean_move_bps"] += (b["entry"] / b["reference"] - 1) * 10000
            if b["shadow_outcome"] in ("UP", "DOWN") and b["outcome"] in ("UP", "DOWN"):
                paired["n"] += 1
                paired["changed_directional_outcome"] += b["shadow_outcome"] != b["outcome"]
                paired["shadow_wins"] += b["direction"] == b["shadow_outcome"]
                paired["execution_wins"] += b["pnl"] > 0
            if b["control_outcome"] == "VOID":
                control["void"] += 1
            elif b["control_outcome"]:
                control["available"] += 1
                control["recovered_primary_void"] += b["outcome"] == "VOID"
                control["different_outcome"] += b["outcome"] != b["control_outcome"]
            control["counterfactual_net"] += b["control_pnl"] or 0
        for cell in delay.values():
            cell["mean_move_bps"] /= cell["n"]
        result[account] = {"decisions": decisions, "informative_blocks": len(blocks),
                           "accuracy_interval": _interval(blocks), "shadow": paired, "settlement_control": control,
                           "delay": dict(delay), "breakdown": dict(by_market)}
        # Accuracy covers all resolved contracts; the bootstrap groups repeats by market expiry.
        decisive = sum(b["pnl"] != 0 for b in closed)
        result[account]["accuracy"] = sum(b["pnl"] > 0 for b in closed) / decisive if decisive else None
    return result


def calibration_eta(root, now):
    """Observed 30-minute slot rates for the existing (regime, method, side, horizon) selector."""
    keys = defaultdict(set)
    for stamp, _, pick, labels in read_cohort(root, now - 15 * DAY, now - MATURE):
        if "C" not in pick.get("chosen", ()):
            continue
        chosen = pick["policies"]["C"]
        for h in HORIZONS_MIN:
            if labels[str(h)] in CLASS:
                key = "|".join(map(str, (pick["regime"], chosen["method"], chosen["direction"], h)))
                keys[key].add(stamp // BLOCK)
    # Elapsed observation time includes quiet periods and HOLD.
    from contextlib import closing
    from research.fixed_time import open_db
    with closing(open_db(root, readonly=True)) as db:
        first = db.execute("""SELECT min(issued_ms) FROM lab_scans
                              WHERE json_extract(data,'$.adaptive_research.version')=?""", (VERSION,)).fetchone()[0]
    days = min(15., max(0., (now - first - MATURE) / DAY)) if first is not None else 0.
    rates = {}
    for key, stamps in keys.items():
        rate = min(48., len(stamps) / days) if days >= 2 else None
        feasible = rate >= 40 / 3 if rate is not None else None
        rates[key] = {"blocks": len(stamps), "per_day": rate, "meets_window_capacity": feasible,
                      "days_from_empty": (120 / rate) + 6 if feasible else None}
    return {"observed_days": days, "floor_days_from_empty": 9, "windows_days": [9, 3, 3],
            "minimum_rate_per_day": 40 / 3, "keys": rates}
