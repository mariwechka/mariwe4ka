"""Stage 43 Intelligent Entry Engine, Profit-to-Risk Intelligence and Dynamic Stake 3.0 (pure functions, virtual only).

The engine separates "likely to win" from "worth buying": a share that wins 95 % of the time is a bad trade at 0.97.
For each side it walks the book for the stake, prices the share in every ec42 fee scenario, lowers the probability by
its error bar and enters only if the conservative expectation clears the registered edge in all scenarios (ec43-v1).
"""
import math

from research.predictive import ecsim42 as S
from research.predictive.protocol43 import PROTOCOL

E = PROTOCOL["entry_engine"]
SE, Z, EDGE = .03, 1.645, .02
SCENARIOS = ("primary", "settlement_2pct", "taker_double")
CLASSES = PROTOCOL["checkpoints"]["timing_classes"]
BANDS = [(.01, .10), (.10, .20), (.20, .30), (.30, .40), (.40, .50), (.50, .60), (.60, .70), (.70, .80), (.80, .90),
         (.90, .99)]
MILESTONES = PROTOCOL["stake_3"]["milestones_usdt"]


def band(cost):
    for lo, hi in BANDS:
        if lo <= cost < hi or (hi == .99 and cost <= 1):
            return f"{lo:.2f}-{hi:.2f}"
    return "below 0.01"


def timing_class(elapsed_s, usable_s):
    """Share of the contract life before the averaging window -> registered timing class."""
    x = min(max(elapsed_s / usable_s, 0.), 1.)
    for name, (lo, hi) in CLASSES.items():
        if lo <= x < hi or (hi == 1. and x == 1.):
            return name
    return "near_expiry"


def side_metrics(p, levels, usdt, tau_s, se=SE):
    """Profit-to-risk numbers of buying `usdt` of one side whose win probability is p, per fee scenario."""
    p_low = p - Z * se
    out = {"p": p, "p_low": p_low, "scenarios": {}}
    for sc in SCENARIOS:
        c = S.all_in_cost(levels, usdt, sc)
        if c is None:
            out["scenarios"][sc] = None
            continue
        fee = S.FEES[sc]["settlement_fee"]
        ev = p * (1 - fee) - c
        out["scenarios"][sc] = {"cost": c, "ev_share": ev, "ev_conservative": p_low * (1 - fee) - c, "roi": ev / c,
                                "roi_conservative": (p_low * (1 - fee) - c) / c,
                                "profit_to_risk": (1 - fee - c) / c,
                                "ev_per_minute": ev / c / max(tau_s / 60, 1 / 60)}
    sc = [v for v in out["scenarios"].values() if v]
    out["fills"] = len(sc) == len(SCENARIOS)
    out["worst_ev_conservative"] = min(v["ev_conservative"] for v in sc) if out["fills"] else None
    out["worst_cost"] = max(v["cost"] for v in sc) if out["fills"] else None
    return out


def max_price(p_low, scenario="taker_double"):
    """Highest share price whose all-in cost still leaves the registered edge (book walked only up to it)."""
    k1, fee = S.FEES[scenario]["taker_k1"], S.FEES[scenario]["settlement_fee"]
    target = p_low * (1 - fee) - EDGE  # solve px + k1 px (1-px) <= target
    lo, hi = 0., 1.
    for _ in range(40):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if mid + k1 * mid * (1 - mid) <= target else (lo, mid)
    return lo


def stake3(capital, peak, p_low, levels, open_exposure=0., same_symbol_open=0, se=SE):
    """Dynamic Stake 3.0: stake_2 (R1 caps, half Kelly on p_low) at the worst-scenario cost, shrunk by uncertainty and
    by drawdown, walking the book only up to the price that keeps the edge. Returns (USDT, reasons); 0 means HOLD."""
    caps = S.PROTOCOL["stake_2"]["caps"]
    peak = max(peak, capital)
    dd = 1 - capital / peak if peak else 1.
    if capital <= 0:
        return 0., ["no capital"]
    if dd >= S.R1["dd_stop"]:
        return 0., [f"drawdown stop {S.R1['dd_stop']:.0%} reached"]
    if same_symbol_open >= caps["same_symbol_open"]:
        return 0., ["a contract on this symbol is already open (correlated)"]
    cap_px = max_price(p_low)
    usable = [(px, sz) for px, sz in levels if px <= cap_px]
    if not usable:
        return 0., [f"no ask at or below {cap_px:.3f}, the highest price that keeps the edge"]
    c = max(S.all_in_cost(usable, S.MIN_STAKE, sc) or 9. for sc in SCENARIOS)
    if c >= 1 or p_low <= c:
        return 0., ["edge disappears when 1 USDT is bought"]
    f = .5 * (p_low - c) / (1 - c) * max(0., 1 - se / .10) * max(0., 1 - dd / S.R1["dd_stop"])
    depth = sum(px * sz for px, sz in usable)
    amount = min(f * capital, S.R1["max_stake"] * capital, caps["max_open_exposure"] * capital - open_exposure,
                 caps["max_book_share"] * depth)
    amount = math.floor(max(amount, 0.) * 100) / 100
    if amount >= capital:
        return 0., ["stake would risk the whole capital"]
    if amount < S.MIN_STAKE:
        return 0., [f"justified stake {amount:.2f} USDT is below the 1 USDT minimum: HOLD, not rounded up"]
    return amount, []


def evaluate(p_up, book, tau_s, capital, peak, open_exposure=0., same_symbol_open=0, se=SE):
    """One checkpoint: metrics of both sides, the best side and ENTER or HOLD with every failed condition."""
    res = {"sides": {}, "action": "HOLD", "side": None, "stake": 0., "reasons": []}
    for side, p in (("UP", p_up), ("DOWN", 1 - p_up)):
        lv = S.side_levels(book, side)
        res["sides"][side] = side_metrics(p, lv, S.MIN_STAKE, tau_s, se) if lv else None
    ok = {s: m for s, m in res["sides"].items() if m and m["fills"]}
    if not ok:
        res["reasons"].append("no side can fill 1 USDT in every fee scenario")
        return res
    side = max(ok, key=lambda s: ok[s]["worst_ev_conservative"])
    m = ok[side]
    res["side"] = side
    res["best"] = m
    if m["worst_ev_conservative"] < EDGE:
        res["reasons"].append(f"conservative EV {m['worst_ev_conservative']:+.3f} per share in the worst fee scenario "
                              f"is below the required {EDGE:+.2f} (p {m['p']:.3f}, cost {m['worst_cost']:.3f})")
        return res
    stake, why = stake3(capital, peak, m["p_low"], S.side_levels(book, side), open_exposure, same_symbol_open, se)
    if stake <= 0:
        res["reasons"] += why
        return res
    worst = side_metrics(m["p"], [(px, sz) for px, sz in S.side_levels(book, side) if px <= max_price(m["p_low"])],
                         stake, tau_s, se)
    if not worst["fills"] or worst["worst_ev_conservative"] < EDGE:
        res["reasons"].append(f"cost after walking the book for {stake:.2f} USDT removes the edge")
        return res
    peak = max(peak, capital)
    res.update(action="ENTER", stake=stake, at_stake=worst,
               max_loss=stake, drawdown_if_lost=1 - (capital - stake) / peak)
    return res


def milestones(capital_path, start=10.):
    """First time each 10 USDT milestone was reached by a ledger path [(ts, capital)]."""
    out = {}
    for ts, c in capital_path:
        for m in MILESTONES:
            if c >= m and m not in out:
                out[m] = ts
    return out


def reason_key(text):
    """Group a HOLD reason by its kind (numbers removed) for counts on the dashboard and in reports."""
    for prefix, key in (("conservative EV", "conservative EV below the required edge in the worst fee scenario"),
                        ("justified stake", "justified stake below the 1 USDT minimum"),
                        ("no side can fill", "book too thin for 1 USDT"), ("no ask at or below", "no ask below the edge price"),
                        ("drawdown stop", "drawdown stop reached"), ("a contract on this symbol", "symbol already open"),
                        ("cost after walking", "edge lost when the book is walked"),
                        ("already entered", "already entered this contract")):
        if text.startswith(prefix):
            return key
    return text[:60]


def growth_eval(returns, hours, capital, path, target=100.):
    """Capital growth from the ledger's real shadow trades (net per USDT staked), no Monte Carlo (ec43-v1 'growth').
    The projection is arithmetic on the observed numbers and is labelled hypothetical."""
    n = len(returns)
    out = {"trades": n, "hours_observed": round(hours, 2), "signals_per_hour": n / hours if hours else None,
           "capital": capital, "milestones": milestones(path), "target": target}
    if n < 2:
        out["status"] = "too few shadow trades for any projection"
        return out
    m, sd = float(sum(returns) / n), float((sum((r - sum(returns) / n) ** 2 for r in returns) / (n - 1)) ** .5)
    out.update(mean_net_per_usdt=m, sd=sd, ci90_mean=[m - 1.645 * sd / n ** .5, m + 1.645 * sd / n ** .5])
    if out["ci90_mean"][0] <= 0:
        out["status"] = "no confirmed edge: the lower 90 % bound of the mean return is <= 0, so no growth projection"
        return out
    g = math.log(1 + .1 * m)  # at most 10 % of capital per trade (R1)
    out.update(status="hypothetical projection, not a result",
               hours_to_target_at_mean=math.log(target / capital) / g / out["signals_per_hour"])
    return out


def _selfcheck():
    book = {"recv_ms": 0, "asks": [["0.95", "100"]], "bids": [["0.90", "100"]]}
    r = evaluate(.96, book, 120, 10., 10.)  # 96 % likely, but 0.95 + fee is not a bargain
    assert r["action"] == "HOLD" and r["side"] == "UP", r
    cheap = {"recv_ms": 0, "asks": [["0.40", "100"]], "bids": [["0.30", "100"]]}
    r = evaluate(.70, cheap, 120, 10., 10.)
    assert r["action"] == "ENTER" and r["side"] == "UP" and r["stake"] == 1., r  # 10 % R1 cap = 1 USDT
    assert stake3(10., 13., .62, [(.4, 100)])[0] == 0  # drawdown 23 % -> stop
    assert growth_eval([.1, -1.], 5, 10., [])["status"].startswith("no confirmed")
    assert reason_key("justified stake 0.4 USDT") == "justified stake below the 1 USDT minimum"
    assert band(.05) == "0.01-0.10" and band(.99) == "0.90-0.99" and timing_class(0, 260) == "start"


_selfcheck()
