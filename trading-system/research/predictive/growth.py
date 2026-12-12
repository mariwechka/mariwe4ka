"""Progressive Capital Growth: one continuous virtual capital, milestones every 10 USDT, checks at each one."""
import math

from research.predictive.protocol39 import PROTOCOL

MILESTONES = PROTOCOL["milestones"]
START = 10.


def roadmap(history, start_ms, now_ms, dd_stop=.20, payout=.85, degraded=False):
    """history: settled staked contracts in order, dicts with ts, stake, result ('WIN'/'LOSS'/'FLAT'/'VOID'),
    capital_after. Returns the milestones, the checks made at each and whether new contracts pause."""
    capital, peak, max_dd, reached, recent = START, START, 0., [], []
    p_be = 1 / (1 + payout)
    for h in history:
        capital = h["capital_after"]
        peak = max(peak, capital)
        max_dd = max(max_dd, 1 - capital / peak)
        if h["result"] in ("WIN", "LOSS"):
            recent = (recent + [h["result"] == "WIN"])[-50:]
        while len(reached) < len(MILESTONES) and capital >= MILESTONES[len(reached)]:
            acc = sum(recent) / len(recent) if recent else None
            se = math.sqrt(p_be * (1 - p_be) / len(recent)) if recent else None
            reached.append({"milestone": MILESTONES[len(reached)], "ts": h["ts"], "capital": capital,
                            "hours": (h["ts"] - start_ms) / 3_600_000, "recent_accuracy": acc,
                            "edge_holds": acc is not None and acc >= p_be - 2 * se,
                            "drawdown": 1 - capital / peak})
    drawdown = 1 - capital / peak
    pause = []
    if degraded:
        pause.append("model degraded")
    if drawdown >= dd_stop / 2:
        pause.append(f"drawdown {drawdown:.1%} is at least half of the {dd_stop:.0%} stop")
    if reached and not reached[-1]["edge_holds"]:
        pause.append(f"edge not confirmed at the {reached[-1]['milestone']} USDT milestone")
    nxt = MILESTONES[len(reached)] if len(reached) < len(MILESTONES) else None
    return {"start": START, "capital": capital, "peak": peak, "drawdown": drawdown, "max_drawdown": max_dd,
            "reached": reached, "next": nxt, "goal": MILESTONES[-1],
            "progress": (capital - START) / (MILESTONES[-1] - START), "hours": (now_ms - start_ms) / 3_600_000,
            "return": capital / START - 1, "contracts": len(history), "pause": pause}
