"""Unvalidated execution accounts for the frozen adaptive shadow decisions."""
import json

from research.fixed_adaptive import VERSION
from research.fixed_lab_signals import HORIZONS_MIN
from research.fixed_time import SETTLE_WINDOW_MS, trade_outcome

POLICIES = ("A", "B", "C")
ACCOUNTS = {f"adaptive_paper_{part}": part for part in POLICIES}
STRATEGY = "adaptive_execution"
SETTLEMENT_CONTROL = "okx-before-expiry-v1"
DDL = """
CREATE TABLE IF NOT EXISTS lab_execution_decisions (
  account TEXT NOT NULL, decision_ms INTEGER NOT NULL, symbol TEXT, status TEXT NOT NULL, reason TEXT NOT NULL,
  PRIMARY KEY(account,decision_ms)
);
CREATE TABLE IF NOT EXISTS lab_execution_control (
  bet_id INTEGER PRIMARY KEY, tick_ms INTEGER, price REAL, outcome TEXT, pnl INTEGER
);
"""


def decision_for(policy, snapshots):
    """Use only the selected asset in the prospectively recorded v2 decision."""
    local = {symbol: snap["adaptive_research"] for symbol, snap in snapshots.items() if "adaptive_research" in snap}
    selected = next(((symbol, detail) for symbol, detail in local.items() if policy in detail["chosen"]), None)
    if not selected:
        reasons = {symbol: detail.get("hold") or detail["policies"].get(policy, {}).get("reason") or "HOLD"
                   for symbol, detail in local.items()}
        return None, reasons
    symbol, detail = selected
    choice = detail["policies"][policy]
    minutes, side = choice["minutes"], choice["direction"]
    if minutes not in HORIZONS_MIN or side not in ("UP", "DOWN") or detail["version"] != VERSION:
        return None, {symbol: "invalid or unregistered candidate"}
    options = choice["horizons"]
    rank = options[minutes]
    calibration = rank["probabilities"]
    evidence = {
        "basis": f"{choice['method']} | {choice['reason']} | {choice['rank_method']} | "
                 f"persistence {choice['persistence_minutes']} min",
        "signal": choice["score"], "expected_value": rank["ev"], "uncertainty": None,
        "probabilities": calibration,
        "supporting": {key: detail["scores"][key] for key in choice["supports"]},
        "opposing": {key: detail["scores"][key] for key in choice["opposes"]},
        "lower_rank": [{"symbol": symbol, "minutes": h, "direction": side,
                        "rank": options[h][choice["rank_method"]]} for h in HORIZONS_MIN if h != minutes],
        "rejected": {}, "policy": policy, "method": choice["method"], "features": detail["evidence"],
        "model_version": VERSION, "observed_tick_ms": snapshots[symbol]["observed_tick_ms"],
    }
    return {"symbol": symbol, "minutes": minutes, "direction": side, "reference": detail["reference_price"],
            "model": VERSION, "regime": detail["regime"], "evidence": evidence}, {}


def active_decisions(db, snapshots, stamp):
    accounts = db.execute("""SELECT a.*,EXISTS(SELECT 1 FROM lab_bets b WHERE b.account=a.id
                             AND b.state IN ('queued','open')) AS busy
                             FROM lab_accounts a WHERE a.strategy=?""", (STRATEGY,)).fetchall()
    status = {}
    for account in accounts:
        name = account["id"]
        policy = ACCOUNTS.get(name)
        if not policy:
            continue
        candidate, reasons = decision_for(policy, snapshots)
        symbol = candidate["symbol"] if candidate else None
        if account["stopped"] or account["balance"] < account["stake"]:
            state, reason = "stopped", "account risk limit"
        elif account["busy"]:
            state, reason = "busy", "one queued or open contract per account"
        elif not candidate:
            state, reason = "hold", " | ".join(f"{s}: {why}" for s, why in reasons.items()) or "no fresh candidates"
        else:
            evidence = json.dumps(candidate["evidence"], separators=(",", ":"), allow_nan=False)
            db.execute("""INSERT OR IGNORE INTO lab_bets
                         (account,symbol,decision_ms,minutes,direction,stake,payout,reference,model,regime,evidence,state)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?,'queued')""",
                       (name, symbol, stamp, candidate["minutes"], candidate["direction"], account["stake"],
                        account["payout"], candidate["reference"], candidate["model"], candidate["regime"], evidence))
            state, reason = "queued", candidate["evidence"]["basis"]
        db.execute("INSERT OR IGNORE INTO lab_execution_decisions VALUES (?,?,?,?,?)",
                   (name, stamp, symbol, state, reason))
        status[name] = {"state": state, "reason": reason, "symbol": symbol, "decision_ms": stamp}
    return status


def record_control_tick(db, row, tick_ms, price):
    if row["account"] in ACCOUNTS and row["expires_ms"] - SETTLE_WINDOW_MS <= tick_ms <= row["expires_ms"]:
        db.execute("""INSERT INTO lab_execution_control(bet_id,tick_ms,price) VALUES (?,?,?)
                    ON CONFLICT(bet_id) DO UPDATE SET tick_ms=excluded.tick_ms,price=excluded.price
                    WHERE outcome IS NULL AND excluded.tick_ms>=tick_ms""", (row["id"], tick_ms, price))


def finish_control(db, row, gap):
    if row["account"] not in ACCOUNTS:
        return
    control = db.execute("SELECT price FROM lab_execution_control WHERE bet_id=?", (row["id"],)).fetchone()
    outcome = trade_outcome(row["entry"], control["price"]) if control and control["price"] is not None and not gap else "VOID"
    pnl = (0 if outcome in ("VOID", "FLAT") else
           row["stake"] * row["payout"] // 100 if outcome == row["direction"] else -row["stake"])
    db.execute("""INSERT INTO lab_execution_control(bet_id,outcome,pnl) VALUES(?,?,?)
                  ON CONFLICT(bet_id) DO UPDATE SET outcome=excluded.outcome,pnl=excluded.pnl""",
               (row["id"], outcome, pnl))
