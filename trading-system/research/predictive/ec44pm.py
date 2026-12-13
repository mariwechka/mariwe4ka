"""Stage 44 Adaptive Position Management (pure functions, virtual only; protocol ec44-v1).

A position is shares of one side bought for 1 USDT. At every checkpoint each registered exit policy compares what the
position fetches if sold now on the actual bids (minus the taker fee) with what holding it is worth (F1 x payout).
The displayed mid or last trade is never used as a sale price, and an unrealised gain is never counted as profit.
"""
import math

from research.predictive import ecsim42 as S
from research.predictive.protocol44 import PROTOCOL

X = PROTOCOL["exit"]
POLICIES = tuple(X["policies"])
SCENARIOS = ("primary", "settlement_2pct", "taker_double")
SE, Z = .03, 1.645
TP, SL, VOLR, CROSS = 1.25, .50, 2.0, 3
MK = PROTOCOL["maker_fees"]
MAKER_SCENARIOS = ("primary", "no_rebate", "as_taker")


def sell_levels(book, side):
    """[(price per share, shares)] a holder of `side` can sell into, best first (single Up book)."""
    if side == "UP":
        return [(float(p), float(s)) for p, s, *_ in book["bids"]]
    return [(1 - float(p), float(s)) for p, s, *_ in book["asks"]]


def sale_value(levels, shares, scenario="primary"):
    """Net USDT received for selling up to `shares` into the levels (taker fee deducted) and the shares sold."""
    k1 = S.FEES[scenario]["taker_k1"]
    got = sold = 0.
    for px, sz in levels:
        q = min(sz, shares - sold)
        if q <= 0:
            break
        got += q * (px - k1 * px * (1 - px))
        sold += q
    return got, sold


def entry(book, side, scenario_all=SCENARIOS):
    """Shares bought for 1 USDT per fee scenario (taker, ask walk); None if any scenario cannot fill."""
    out = {}
    for sc in scenario_all:
        sh, spent, avg = S.walk(S.side_levels(book, side), 1., sc)
        if spent < 1 - 1e-6:
            return None
        out[sc] = {"shares": sh, "cost": avg}
    return out


def new_state(pos):
    """Per policy: fraction of the original shares still held, realised USDT per scenario, partial flag, exit time."""
    return {k: {"held": 1., "realised": {sc: 0. for sc in SCENARIOS}, "partial": False, "closed_d": None}
            for k in POLICIES}


def decide(policy, st, ctx):
    """One policy at one checkpoint -> (action, fraction of original shares to sell, reason).
    ctx: p (F1 of the held side), sale_share (primary net per share for the held shares), sale_pos (primary value of
    the position held, USDT), spent (primary USDT), volr, cross60, can_exit."""
    if st["held"] <= 0:
        return "CLOSED", 0., "position already closed"
    if not ctx["can_exit"]:
        return "WAIT_FOR_EXPIRY", 0., "inside the last W + 5 s: no exit assumed (OKX cut-off not published)"
    if ctx.get("sale_share") is None:
        return "HOLD_POSITION", 0., "no bid to sell into"
    fee = S.FEES["primary"]["settlement_fee"]
    p, sale = ctx["p"], ctx["sale_share"]
    hold, low, high = p * (1 - fee), (p - Z * SE) * (1 - fee), (p + Z * SE) * (1 - fee)
    if policy == "P0_hold":
        return "HOLD_POSITION", 0., "reference: hold to expiry"
    if policy == "P1_take_profit":
        if ctx["sale_pos"] >= TP * ctx["spent"]:
            return "CLOSE_POSITION", st["held"], f"sale {ctx['sale_pos']:.3f} >= {TP} x spent"
        return "HOLD_POSITION", 0., "take-profit level not reached"
    if policy == "P2_stop_loss":
        if 0 < ctx["sale_pos"] <= SL * ctx["spent"]:
            return "CLOSE_POSITION", st["held"], f"sale {ctx['sale_pos']:.3f} <= {SL} x spent"
        return "HOLD_POSITION", 0., "loss limit not reached"
    if policy == "P3_ev_exit":
        if sale >= low:
            return "CLOSE_POSITION", st["held"], f"sale/share {sale:.3f} >= pessimistic hold {low:.3f}"
        return "HOLD_POSITION", 0., f"hold {hold:.3f} > sale/share {sale:.3f}"
    if policy == "P4_regime":
        if (ctx.get("volr") or 0) >= VOLR or (ctx.get("cross60") or 0) >= CROSS:
            return "CLOSE_POSITION", st["held"], "volatility or strike-crossing regime change"
        return "HOLD_POSITION", 0., "regime unchanged"
    if policy == "P5_adaptive":
        if sale >= high:
            return "CLOSE_POSITION", st["held"], f"sale/share {sale:.3f} >= optimistic hold {high:.3f}"
        if sale >= hold and not st["partial"]:
            return "PARTIAL_CLOSE", st["held"] / 2, f"sale/share {sale:.3f} >= hold {hold:.3f}: take half"
        return "HOLD_POSITION", 0., f"hold {hold:.3f} vs sale/share {sale:.3f}"
    raise ValueError(policy)


def apply(st, pos, frac, sell_lv, action, d):
    """Sell `frac` of the original shares on the levels in every scenario; a thin book leaves the rest held."""
    if frac <= 0:
        return 0.
    sold_frac = frac
    for sc in SCENARIOS:
        want = pos[sc]["shares"] * frac
        got, sold = sale_value(sell_lv, want, sc)
        st["realised"][sc] += got
        if sc == "primary":
            sold_frac = sold / pos[sc]["shares"]
    st["held"] = max(0., st["held"] - sold_frac)
    if action == "PARTIAL_CLOSE":
        st["partial"] = True
    if st["held"] <= 1e-9:
        st["held"], st["closed_d"] = 0., d
    return sold_frac


def settle(st, pos, win):
    """Net per scenario of 1 USDT spent: realised sales plus the held remainder paid at expiry."""
    return {sc: st["realised"][sc] + st["held"] * pos[sc]["shares"] * (win * (1 - S.FEES[sc]["settlement_fee"])) - 1.
            for sc in SCENARIOS}


def step(states, pos, book, ctx, d):
    """All policies at one checkpoint; returns [(policy, action, frac_sold, reason)] for non-HOLD actions."""
    out = []
    lv = sell_levels(book, pos["side"]) if book else []
    for k in POLICIES:
        st = states[k]
        held_sh = st["held"] * pos["primary"]["shares"]
        sale_pos, sold = sale_value(lv, held_sh) if lv else (0., 0.)
        c = dict(ctx, sale_pos=sale_pos, spent=st["held"] * 1.,  # spent on the shares still held (1 USDT in total)
                 sale_share=sale_pos / sold if sold > 0 and sold >= held_sh - 1e-9 else None)
        action, frac, why = decide(k, st, c)
        if action in ("CLOSE_POSITION", "PARTIAL_CLOSE"):
            out.append((k, action, apply(st, pos, frac, lv, action, d), why))
    return out


# ---------- maker entry (hypothetical queue model) ----------
def maker_limit(book, side):
    """Limit buy for `side` at its best bid rounded down to the 0.01 grid; queue = size resting at or above it."""
    if side == "UP":
        lv = [(float(p), float(s)) for p, s, *_ in book["bids"]]
    else:
        lv = [(1 - float(p), float(s)) for p, s, *_ in book["asks"]]
    if not lv:
        return None
    px = math.floor(lv[0][0] * 100 + 1e-9) / 100
    if px < .01:
        return None
    return {"px": px, "queue": sum(s for p, s in lv if p >= px - 1e-12)}


def maker_fill(limit, side, trades, t0_ms, life_ms=MK["order_life_s"] * 1000):
    """trades: [(ts_ms, up_px, sz)] after placement. A: a trade strictly through the limit; B: volume at or through
    it beyond the queue ahead plus our size. Touching the price alone is never a fill."""
    px, our = limit["px"], 1. / limit["px"]
    vol, a, b = 0., None, None
    for ts, upx, sz in trades:
        if ts <= t0_ms or ts > t0_ms + life_ms:
            continue
        sp = upx if side == "UP" else 1 - upx  # the price of our side in that trade
        if sp < px - 1e-9 and a is None:
            a = ts
        if sp <= px + 1e-9:
            vol += sz
            if b is None and vol >= limit["queue"] + our:
                b = ts
    return {"A": a, "B": b if b is not None else a}


def maker_net(px, win, scenario):
    """Net of 1 USDT filled at the limit `px` with the maker fee/rebate of the scenario."""
    m = MK[scenario]
    cost = px + m["maker_k"] * px * (1 - px)
    return (1. / cost) * win * (1 - m["settlement_fee"]) - 1.


# ---------- Dynamic Stake 4.0 (research replay only) ----------
def stake4(capital, peak, mu_low, m2, depth_usdt, open_exposure=0., same_symbol_open=0):
    """Half Kelly for a managed payoff per USDT (f = 0.5 mu_low / E[r^2]) under the unchanged R1 caps."""
    caps = S.PROTOCOL["stake_2"]["caps"]
    peak = max(peak, capital)
    dd = 1 - capital / peak if peak else 1.
    if capital <= 0 or dd >= S.R1["dd_stop"]:
        return 0., "drawdown stop or no capital"
    if same_symbol_open >= caps["same_symbol_open"]:
        return 0., "a contract on this symbol is already open"
    if mu_low is None or mu_low <= 0 or not m2:
        return 0., "no positive lower bound of the managed return: HOLD"
    f = .5 * mu_low / m2 * max(0., 1 - dd / S.R1["dd_stop"])
    amount = min(f * capital, S.R1["max_stake"] * capital, caps["max_open_exposure"] * capital - open_exposure,
                 caps["max_book_share"] * depth_usdt)
    amount = math.floor(max(amount, 0.) * 100) / 100
    if amount >= capital:
        return 0., "stake would risk the whole capital"
    if amount < S.MIN_STAKE:
        return 0., f"justified stake {amount:.2f} USDT is below the 1 USDT minimum: HOLD, not rounded up"
    return amount, ""


def _selfcheck():
    book = {"asks": [["0.60", "100"]], "bids": [["0.40", "100"]]}
    pos = dict(entry(book, "UP"), side="UP")
    assert abs(pos["primary"]["cost"] - (.6 + .045 * .6 * .4)) < 1e-9
    g, s = sale_value(sell_levels(book, "UP"), pos["primary"]["shares"])
    assert s == pos["primary"]["shares"] and abs(g / s - (.4 - .045 * .4 * .6)) < 1e-9  # bid, not mid
    dpos = dict(entry(book, "DOWN"), side="DOWN")  # Down buys at 1 - bid = 0.60, sells at 1 - ask = 0.40
    assert abs(dpos["primary"]["cost"] - pos["primary"]["cost"]) < 1e-9
    st = new_state(pos)
    ctx = {"p": .9, "volr": 1., "cross60": 0, "can_exit": True}
    acts = step(st, pos, book, ctx, 20)
    assert not acts  # a 0.40 bid is worth less than holding a 0.9 share: everyone holds, stop-loss not hit (0.66 > 0.5)
    st2 = new_state(pos)
    rich = {"asks": [["0.99", "100"]], "bids": [["0.97", "100"]]}
    acts = dict((k, a) for k, a, *_ in step(st2, pos, rich, {"p": .8, "volr": 1., "cross60": 0, "can_exit": True}, 30))
    assert acts == {"P1_take_profit": "CLOSE_POSITION", "P3_ev_exit": "CLOSE_POSITION", "P5_adaptive": "CLOSE_POSITION"}
    net = settle(st2["P1_take_profit"], pos, 0)
    assert net["primary"] > .5  # profit was realised before a losing expiry
    assert settle(st2["P0_hold"], pos, 0)["primary"] == -1.
    thin = {"asks": [], "bids": [["0.97", "0.5"]]}
    st3 = new_state(pos)
    step(st3, pos, thin, {"p": .5, "volr": 1., "cross60": 0, "can_exit": True}, 40)
    assert st3["P3_ev_exit"]["held"] == 1.  # cannot sell the whole position into 0.5 share: no sale_share, held
    assert decide("P0_hold", new_state(pos)["P0_hold"], dict(ctx, can_exit=False, sale_share=.1, sale_pos=.1,
                                                              spent=1.))[0] == "WAIT_FOR_EXPIRY"
    lim = maker_limit({"bids": [["0.555", "10"], ["0.55", "5"]], "asks": []}, "UP")
    assert lim == {"px": .55, "queue": 15.}
    assert maker_fill(lim, "UP", [(1500, .55, 100.)], 1000)["A"] is None  # touch is not a fill
    f = maker_fill(lim, "UP", [(1500, .55, 100.), (1600, .54, 1.)], 1000)
    assert f["A"] == 1600 and f["B"] == 1500
    assert maker_net(.5, 1, "primary") > maker_net(.5, 1, "as_taker")
    assert stake4(10, 10, -.01, .5, 100)[0] == 0
    assert stake4(10, 10, .05, .25, 100)[0] == 1.0  # f = 0.1 -> 1.00, capped by R1 10 %
    assert stake4(10, 10, .02, .5, 100)[0] == 0  # 0.2 USDT is not rounded up
    return True


if __name__ == "__main__":
    print(_selfcheck())
