"""Read-only audit of every laboratory account. Run: python -m research.predictive.lab_audit COPY.sqlite3 OUT.json"""
import json
import sqlite3
import sys

from scipy.stats import binomtest

SCALE = 1e6
BREAK_EVEN = 1 / 1.85


def audit(path):
    db = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
    accounts = db.execute("SELECT id, strategy, balance, peak, stake, payout, max_dd, stopped FROM lab_accounts ORDER BY id").fetchall()
    out = []
    for aid, strategy, balance, peak, stake, payout, max_dd, stopped in accounts:
        bets = db.execute("SELECT outcome, pnl, balance_after, stake FROM lab_bets WHERE account=? AND state='closed' "
                          "ORDER BY COALESCE(exit_ms, decision_ms), id", (aid,)).fetchall()
        wins = sum(1 for o, p, *_ in bets if (p or 0) > 0)
        losses = sum(1 for o, p, *_ in bets if (p or 0) < 0)
        voids = sum(1 for o, *_ in bets if o == "VOID")
        gain = sum(p for _, p, *_ in bets if (p or 0) > 0) / SCALE
        loss = -sum(p for _, p, *_ in bets if (p or 0) < 0) / SCALE
        equity, top, dd = 10., 10., 0.
        for _, p, *_ in bets:
            equity += (p or 0) / SCALE
            top = max(top, equity)
            dd = max(dd, 1 - equity / top)
        n = wins + losses
        pv = binomtest(wins, n, BREAK_EVEN, alternative="greater").pvalue if n else None
        p_worse = binomtest(wins, n, BREAK_EVEN, alternative="less").pvalue if n else None
        if n < 100:
            value = "too few decisive contracts to judge"
        elif p_worse is not None and p_worse < .05:
            value = "significantly below break-even: propose moving to shadow-only"
        elif pv is not None and pv < .05:
            value = "above break-even (unadjusted): keep and re-test on new data"
        else:
            value = "indistinguishable from break-even: low research value, propose shadow-only"
        out.append({"id": aid, "strategy": strategy, "balance": balance / SCALE, "stopped": bool(stopped),
                    "contracts": len(bets), "wins": wins, "losses": losses, "voids": voids,
                    "void_rate": voids / len(bets) if bets else None, "accuracy": wins / n if n else None,
                    "net": (gain - loss), "profit_factor": gain / loss if loss else None, "max_drawdown": dd,
                    "p_above_break_even": pv, "p_below_break_even": p_worse, "assessment": value})
    return out


if __name__ == "__main__":
    rows = audit(sys.argv[1])
    with open(sys.argv[2], "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=1)
    for r in rows:
        print(f"{r['strategy'][:28]:28} bal {r['balance']:6.2f} n {r['contracts']:4} acc "
              f"{(r['accuracy'] or 0):.3f} net {r['net']:+6.2f} PF {(r['profit_factor'] or 0):.2f} dd {r['max_drawdown']:.2f} "
              f"void {(r['void_rate'] or 0):.2f} {'STOP' if r['stopped'] else ''} | {r['assessment']}")
