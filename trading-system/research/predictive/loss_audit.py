"""Audit of closed laboratory contracts: what went wrong, and does any pattern survive a later period.

Reads a *copy* of fixed_time.sqlite3. Unit of evidence is a market event (symbol, decision time, horizon,
direction), because several accounts often bet the same event; counting bets would overstate the sample.
"""
import json
import math
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

PAYOUT = .85
BREAK_EVEN = 1 / (1 + PAYOUT)


def load(path):
    db = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)  # a frozen copy, never the live file
    db.row_factory = sqlite3.Row
    rows = db.execute("""SELECT id, account, symbol, decision_ms, minutes, direction, reference, model, regime,
                         entry_lag, entry, exit, outcome, pnl, void_reason, evidence
                         FROM lab_bets WHERE state='closed' ORDER BY decision_ms, id""").fetchall()
    return [dict(r) for r in rows]


def _num(value):
    return value if isinstance(value, (int, float)) and math.isfinite(value) else None


def classify(bet):
    """win / loss / flat / void and, for a loss, the most plausible cause."""
    if bet["outcome"] == "VOID":
        return "void", bet["void_reason"] or "legacy_unclassified"
    if bet["pnl"] > 0:
        return "win", None
    if bet["pnl"] == 0:
        return "flat", None
    sign = 1 if bet["direction"] == "UP" else -1
    ref, entry, exit_ = bet["reference"], bet["entry"], bet["exit"]
    if ref and entry and exit_ and sign * (exit_ - ref) > 0 >= sign * (exit_ - entry):
        return "loss", "execution"  # direction was right from the signal price; the fill price made it lose
    if (bet["entry_lag"] or 0) > 1000:
        return "loss", "data_latency"
    return "loss", "prediction"


def context(bet):
    """Pre-decision context only (evidence was written at decision time)."""
    try:
        e = json.loads(bet["evidence"] or "{}")
    except ValueError:
        e = {}
    f = e.get("features") or {}
    tech = f.get("tech") or {}
    book = f.get("book") or {}
    sign = 1 if bet["direction"] == "UP" else -1
    ref = bet["reference"]
    out = {"opposing": bool(e.get("opposing")), "uncertainty": e.get("uncertainty")}
    atr = _num(f.get("atr_relative"))
    out["atr_relative"] = atr
    sup, res = _num(tech.get("support")), _num(tech.get("resistance"))
    if ref and sup and res and atr:
        # distance (in ATRs) to the level standing against the bet
        against = res - ref if sign > 0 else ref - sup
        out["level_against_atr"] = against / (ref * atr)
    imb = _num(book.get("mean_imbalance_5"))
    out["book_agrees"] = None if imb is None or imb == 0 else (imb > 0) == (sign > 0)
    adx = _num(tech.get("adx"))
    out["adx"] = adx
    b15 = _num(f.get("bar_15m"))
    out["against_15m"] = None if b15 is None or b15 == 0 else (b15 > 0) != (sign > 0)
    return out


def _bucket(name, value):
    if value is None:
        return "missing"
    if isinstance(value, bool):
        return str(value)
    cuts = {"atr_relative": (.0004, .0008, .0015), "level_against_atr": (.5, 1, 2), "adx": (20, 25, 35),
            "entry_lag": (250, 500, 1000)}[name]
    for c in cuts:
        if value < c:
            return f"<{c}"
    return f">={cuts[-1]}"


def events(bets):
    """Collapse identical market events; keep accounts as a list."""
    grouped = {}
    for b in bets:
        kind, cause = classify(b)
        key = (b["symbol"], b["decision_ms"], b["minutes"], b["direction"])
        if key not in grouped:
            grouped[key] = {**b, "kind": kind, "cause": cause, "accounts": [], **context(b)}
        grouped[key]["accounts"].append(b["account"])
    return list(grouped.values())


def _rate(rows):
    w = sum(r["kind"] == "win" for r in rows)
    l = sum(r["kind"] == "loss" for r in rows)
    return w, l, (w / (w + l) if w + l else None)


def _binom_p(w, n, p=BREAK_EVEN):
    """Two-sided exact binomial p-value against the break-even rate."""
    from scipy.stats import binomtest
    return float(binomtest(w, n, p).pvalue) if n else None


def audit(path):
    bets = load(path)
    ev = events(bets)
    decisive = [e for e in ev if e["kind"] in ("win", "loss")]
    half = decisive[len(decisive) // 2]["decision_ms"] if decisive else 0
    report = {"bets": len(bets), "events": len(ev), "break_even": BREAK_EVEN,
              "kinds": defaultdict(int), "loss_causes": defaultdict(int), "void_reasons": defaultdict(int)}
    for e in ev:
        report["kinds"][e["kind"]] += 1
        if e["kind"] == "loss":
            report["loss_causes"][e["cause"]] += 1
        if e["kind"] == "void":
            report["void_reasons"][e["cause"]] += 1
    w, l, acc = _rate(decisive)
    report["overall"] = {"wins": w, "losses": l, "accuracy": acc, "p_vs_break_even": _binom_p(w, w + l)}
    dims = {
        "symbol": lambda e: e["symbol"], "minutes": lambda e: e["minutes"], "regime": lambda e: e["regime"],
        "model": lambda e: e["model"], "direction": lambda e: e["direction"],
        "opposing_signals": lambda e: e["opposing"], "book_agrees": lambda e: _bucket("x", e["book_agrees"]) if e["book_agrees"] is None else str(e["book_agrees"]),
        "against_15m_bar": lambda e: "missing" if e["against_15m"] is None else str(e["against_15m"]),
        "atr_relative": lambda e: _bucket("atr_relative", e["atr_relative"]),
        "level_against_atr": lambda e: _bucket("level_against_atr", e.get("level_against_atr")),
        "adx": lambda e: _bucket("adx", e["adx"]), "entry_lag_ms": lambda e: _bucket("entry_lag", e["entry_lag"]),
    }
    # Discovery on the first half, confirmation on the second: a pattern counts only if it repeats.
    findings, tests = {}, []
    for name, key in dims.items():
        groups = defaultdict(lambda: ([], []))
        for e in decisive:
            groups[str(key(e))][e["decision_ms"] >= half].append(e)
        table = {}
        for value, (first, second) in sorted(groups.items()):
            w1, l1, a1 = _rate(first)
            w2, l2, a2 = _rate(second)
            table[value] = {"discovery": [w1, l1, a1], "confirmation": [w2, l2, a2]}
            if w1 + l1 >= 30 and a1 is not None and abs(a1 - BREAK_EVEN) > .05 and w2 + l2 >= 20:
                tests.append((name, value, w2, w2 + l2, a1 > BREAK_EVEN))
        findings[name] = table
    # Holm correction over every confirmation test that discovery nominated.
    pvals = sorted(((_binom_p(w, n), name, value, w, n, up) for name, value, w, n, up in tests), key=lambda t: t[0])
    confirmed = []
    m = len(pvals)
    for i, (p, name, value, w, n, up) in enumerate(pvals):
        same_side = (w / n > BREAK_EVEN) == up
        if p is not None and p <= .05 / (m - i) and same_side:
            confirmed.append({"dimension": name, "value": value, "wins": w, "n": n, "accuracy": w / n, "p": p})
        else:
            break
    report.update(split_ms=half, by_dimension=findings, nominated=len(tests), confirmed=confirmed)
    exec_losses = [e for e in ev if e["kind"] == "loss" and e["cause"] == "execution"]
    report["execution_losses"] = len(exec_losses)
    return json.loads(json.dumps(report, default=dict))


if __name__ == "__main__":
    result = audit(sys.argv[1])
    Path(sys.argv[2]).write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("bets", "events", "kinds", "loss_causes", "overall",
                                             "nominated", "confirmed", "execution_losses")}, indent=1))
