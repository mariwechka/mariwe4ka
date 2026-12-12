"""Stage 42: Event Contracts execution simulator and Dynamic Stake Intelligence 2.0 (pure functions, virtual only).

The unified book quotes the Up share. Buying Up takes the asks; buying Down takes the bids, a Down share costing 1 - bid.
Fees per share: taker K1 * P * (1 - P) (OKX notice 29.04.2026, provisional), optional settlement fee on winning shares.
Statuses follow protocol42: a contract never counts as WIN/LOSS unless it was FILLED or PARTIALLY_FILLED.
"""
import math

from research.predictive.protocol42 import PROTOCOL

FEES = PROTOCOL["fees"]
STATUSES = tuple(PROTOCOL["simulator_statuses"])
QUOTE_MAX_AGE_MS = 5000
MIN_STAKE = PROTOCOL["stake_2"]["min_stake"]
R1 = {"max_stake": .10, "dd_stop": .20}  # protocol39 risk level R1, never raised here


def side_levels(book, side):
    """[(price per share, shares)] the buyer of `side` can take, best first."""
    if side == "UP":
        return [(float(p), float(s)) for p, s, *_ in book["asks"]]
    return [(1 - float(p), float(s)) for p, s, *_ in book["bids"]]


def fee_per_share(price, scenario="primary"):
    return FEES[scenario]["taker_k1"] * price * (1 - price)


def walk(levels, usdt, scenario="primary", max_px=None):
    """Buy shares for up to `usdt` (price + taker fee) walking the levels; returns shares, spent, avg all-in cost."""
    shares = spent = 0.
    for px, sz in levels:
        if max_px is not None and px > max_px:
            break
        unit = px + fee_per_share(px, scenario)
        take = min(sz, (usdt - spent) / unit)
        if take <= 0:
            break
        shares += take
        spent += take * unit
        if spent >= usdt - 1e-9:
            break
    return shares, spent, (spent / shares if shares else None)


def all_in_cost(levels, usdt, scenario="primary"):
    """Average all-in cost per share for a full fill of `usdt`, or None if the book is too thin."""
    shares, spent, avg = walk(levels, usdt, scenario)
    return avg if spent >= usdt - 1e-6 else None


def payoff(shares, spent, win, scenario="primary"):
    """Net result of a filled position at settlement."""
    if not win:
        return -spent
    return shares * (1 - FEES[scenario]["settlement_fee"]) - spent


def ws_current(sessions, recv_ms, decision_ms):
    """Protocol v2: a WebSocket book is current while the collector session that received it is alive."""
    return recv_ms <= decision_ms and any(c <= recv_ms and a >= decision_ms - QUOTE_MAX_AGE_MS for c, a in sessions)


def execute(book, side, usdt, decision_ms, win, scenario="primary", max_px=None):
    """Virtual taker order at decision time against the last book received at or before it. A book flagged
    `current` (WebSocket session alive) is not aged out; others expire after 5 s."""
    out = {"side": side, "stake": usdt, "status": None, "shares": 0., "spent": 0., "avg_cost": None, "net": 0.}
    stale = decision_ms - book["recv_ms"] > QUOTE_MAX_AGE_MS and not book.get("current") if book else True
    if book is None or stale or book["recv_ms"] > decision_ms:
        out["status"] = "DATA_UNAVAILABLE"
        return out
    shares, spent, avg = walk(side_levels(book, side), usdt, scenario, max_px)
    out.update(shares=shares, spent=spent, avg_cost=avg)
    if shares <= 0:
        out["status"] = "ORDER_NOT_FILLED"
        return out
    filled = "FILLED" if spent >= usdt - 1e-6 else "PARTIALLY_FILLED"
    if win is None:  # outcome not known yet: the position is open
        out["status"] = filled
        return out
    out.update(status="WIN" if win else "LOSS", fill=filled, net=payoff(shares, spent, win, scenario))
    return out


def stake2(capital, peak, p_low, levels, open_exposure=0., same_symbol_open=0, scenario="primary"):
    """Dynamic Stake Intelligence 2.0: stake in USDT or HOLD with the reasons.

    Half Kelly for a share bought at all-in cost c that pays 1: f = 0.5 * (p_low - c) / (1 - c), capped by R1, by the
    open-exposure cap, by half of the visible depth, floored to cents; below 1 USDT -> HOLD (never rounded up).
    """
    caps = PROTOCOL["stake_2"]["caps"]
    reasons, peak = [], max(peak, capital)
    if capital <= 0:
        return 0., ["no capital"]
    if 1 - capital / peak >= R1["dd_stop"]:
        return 0., [f"drawdown stop {R1['dd_stop']:.0%} reached"]
    if same_symbol_open >= caps["same_symbol_open"]:
        return 0., ["a contract on this symbol is already open (correlated)"]
    if not levels:
        return 0., ["no quotes on this side"]
    c = all_in_cost(levels, MIN_STAKE, scenario)
    if c is None:
        return 0., ["book cannot fill 1 USDT"]
    if p_low is None or p_low <= c:
        return 0., [f"lower win probability {p_low if p_low is None else round(p_low, 3)} <= all-in cost {c:.3f}"]
    f = .5 * (p_low - c) / (1 - c)
    depth = sum(px * sz for px, sz in levels)
    amount = min(f * capital, R1["max_stake"] * capital, caps["max_open_exposure"] * capital - open_exposure,
                 caps["max_book_share"] * depth)
    amount = math.floor(max(amount, 0.) * 100) / 100
    if amount >= capital:
        return 0., ["stake would risk the whole capital"]
    if amount < MIN_STAKE:
        reasons.append(f"justified stake {amount:.2f} USDT is below the 1 USDT minimum: HOLD, not rounded up")
        return 0., reasons
    c_full = all_in_cost(levels, amount, scenario)
    if c_full is None or p_low <= c_full:
        return 0., [f"cost after walking the book for {amount:.2f} USDT removes the edge"]
    return amount, reasons


def _selfcheck():
    book = {"recv_ms": 1000, "asks": [["0.50", "1"], ["0.60", "10"]], "bids": [["0.40", "5"]]}
    s, spent, avg = walk(side_levels(book, "UP"), 1.)
    assert abs(spent - 1) < 1e-9 and 1 < s < 2 and .5 < avg < .6
    assert execute(book, "DOWN", 1., 7000, True)["status"] == "DATA_UNAVAILABLE"
    r = execute(book, "DOWN", 1., 2000, True)
    assert r["status"] == "WIN" and r["fill"] == "FILLED" and r["net"] > 0
    assert stake2(10., 10., .52, side_levels(book, "UP"))[0] == 0.  # edge too small -> HOLD


_selfcheck()
