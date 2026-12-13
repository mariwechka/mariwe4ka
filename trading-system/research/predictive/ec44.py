"""Stage 44 study (protocol ec44-v1): early exit policies, contract price forecasting, maker entry, spread, stake 4.0.

  python -m research.predictive.ec44 EVENTS_DB INDEX_DB WS_DB MICRO_DB OUT_JSON [MODELS_OUT_JSON]

Exploration only (contracts expiring before 16.12.2026); every number is EXPLORATORY. The same ec43 checkpoints
(F1 from index seconds <= t-1, books received <= t) drive entries and exits; exits use the real bids, never the mid.
Confirmation is done by the ec44 shadow manager on its own live records from 19.12.2026 (ec44agent.confirm).
"""
import json
import math
import sqlite3
import sys
import time

import numpy as np
from scipy.stats import norm

from research.predictive import ec42, ec43
from research.predictive import ec43entry as E
from research.predictive import ec44pm as PM
from research.predictive import ecsim42 as S
from research.predictive.protocol44 import PROTOCOL, VERSION, digest

D = PROTOCOL["data"]
COHORTS = tuple(PROTOCOL["cohorts"])[:3]
CP_FEATS = ["dx30", "z", "tau", "volr", "spread", "imb", "upd", "gap", "dmid30"]
boot = ec43.boot_mean


def cohort_entries(rows):
    """First qualifying fresh checkpoint per cohort -> {cohort: (row index, side)}."""
    out = {}
    for i, r in enumerate(rows):
        if not r["fresh"]:
            continue
        pu = r["p_up"]
        if "C3_f1_first" not in out:
            out["C3_f1_first"] = (i, "UP" if pu >= .5 else "DOWN")
        if "C2_favourite" not in out and max(pu, 1 - pu) >= .85:
            out["C2_favourite"] = (i, "UP" if pu >= .5 else "DOWN")
        if "C1_engine" not in out and r.get("qualifies"):
            out["C1_engine"] = (i, r["eng_side"])
    return out


def manage(rows, books, i0, side, y, dur):
    """Run every policy on one position from checkpoint i0 to expiry; returns per-policy nets, actions, holding s."""
    pos = PM.entry(books[i0], side)
    if pos is None:
        return None
    pos["side"] = side
    states = PM.new_state(pos)
    acts = []
    for i in range(i0 + 1, len(rows)):
        r = rows[i]
        if not r["fresh"] or books[i] is None:
            continue
        p = r["p_up"] if side == "UP" else 1 - r["p_up"]
        ctx = {"p": p, "volr": r.get("volr"), "cross60": r.get("cross60"), "can_exit": True}
        for k, a, frac, why in PM.step(states, pos, books[i], ctx, r["d"]):
            acts.append((k, a))
    win = y if side == "UP" else 1 - y
    d0 = rows[i0]["d"]
    return {"net": {k: PM.settle(st, pos, win) for k, st in states.items()},
            "hold_s": {k: ((st["closed_d"] if st["closed_d"] is not None else dur) - d0) for k, st in states.items()},
            "actions": acts, "cost": pos["primary"]["cost"], "win": win}


def mdd(x):
    c = np.cumsum(x)
    return float(np.max(np.maximum.accumulate(np.concatenate([[0.], c]))[1:] - c)) if len(c) else 0.


def summarise_exits(items):
    """items: [(hour, t, managed result)] of one cohort -> per policy and scenario mean, paired diff vs P0, Holm."""
    out = {"positions": len(items)}
    if not items:
        return out
    items = sorted(items, key=lambda x: x[1])
    hours = [h for h, _, _ in items]
    res = [m for _, _, m in items]
    out["accuracy"] = float(np.mean([m["win"] for m in res]))
    out["mean_cost"] = float(np.mean([m["cost"] for m in res]))
    pol = {}
    for k in PM.POLICIES:
        e = {"actions": {}, "mean_hold_min": float(np.mean([m["hold_s"][k] for m in res]) / 60)}
        for m in res:
            for kk, a in m["actions"]:
                if kk == k:
                    e["actions"][a] = e["actions"].get(a, 0) + 1
        for sc in PM.SCENARIOS:
            x = np.array([m["net"][k][sc] for m in res])
            e[sc] = {"net_per_usdt": boot(x, hours), "total_flat_1": float(x.sum()), "max_drawdown_flat_1": mdd(x),
                     "net_per_usdt_minute": float(x.sum() / max(sum(m["hold_s"][k] for m in res) / 60, 1e-9))}
            if k != "P0_hold":
                e[sc]["vs_hold"] = boot(x - np.array([m["net"]["P0_hold"][sc] for m in res]), hours)
        pol[k] = e
    out["policies"] = pol
    for sc in PM.SCENARIOS:
        ks = [k for k in PM.POLICIES[1:] if pol[k][sc].get("vs_hold")]
        adj = ec42.holm([pol[k][sc]["vs_hold"]["p_le_0"] for k in ks]) if ks else []
        for k, a in zip(ks, adj):
            pol[k][sc]["vs_hold"]["p_holm"] = a
    return out


def price_rows(rows, books, ms):
    """CP1 rows: features at checkpoint i, target = Up mid 30 s later (both fresh), plus the round-trip legs."""
    out = []
    by_d = {r["d"]: (r, b) for r, b in zip(rows, books) if r["fresh"] and r.get("mid") is not None and b}
    for d, (r, b) in by_d.items():
        nxt, prv = by_d.get(d + 30), by_d.get(d - 30)
        if nxt is None or "volr" not in r:
            continue
        s = 1. if r["lead_up"] else -1.
        f = {"dx30": s * r["o_mom30"], "z": float(np.clip(norm.ppf(min(max(r["p_up"], 1e-4), 1 - 1e-4)), -4, 4)),
             "tau": r["tau"], "volr": r["volr"], "spread": r["spread"], "imb": s * r.get("o_ec_imb5", 0.),
             "upd": r.get("ec_updates30", 0.), "gap": r["mid"] - r["p_up"],
             "dmid30": r["mid"] - prv[0]["mid"] if prv else 0.}
        out.append({**f, "target": nxt[0]["mid"] - r["mid"], "t": r["t"], "hour": r["hour"], "y": r["y"],
                    "p_up": r["p_up"], "mid": r["mid"], "legs": legs(b, nxt[1]), "inst": r["inst"]})
    return out


def legs(b, b_next):
    """Buy 1 USDT of each side at the asks of `b`; net if sold at once into `b` and 30 s later into `b_next` (bids)."""
    out = {}
    for side in ("UP", "DOWN"):
        pos = PM.entry(b, side, ("primary",))
        if pos:
            sh = pos["primary"]["shares"]
            got, sold = PM.sale_value(PM.sell_levels(b_next, side), sh)
            out[side] = got - 1. if sold >= sh - 1e-9 else None
            got, sold = PM.sale_value(PM.sell_levels(b, side), sh)
            out[side + "_rt_now"] = got - 1. if sold >= sh - 1e-9 else None
    return out


def cp1(rows, frozen=None):
    """Ridge forecast of the 30 s Up-mid change vs no change and vs an F1 pull; economic round trip on the test part."""
    from sklearn.linear_model import Ridge
    if len(rows) < 500:
        return {"n": len(rows), "status": "insufficient"}, None
    rows = sorted(rows, key=lambda r: r["t"])
    X = np.array([[r[c] for c in CP_FEATS] for r in rows], float)
    y = np.array([r["target"] for r in rows])
    if frozen is None:
        cut = rows[int(len(rows) * .6)]["t"]
        tr = np.array([r["t"] < cut - 3600 for r in rows])
        te = np.array([r["t"] >= cut for r in rows])
    else:
        tr, te = np.zeros(len(rows), bool), np.ones(len(rows), bool)
    if frozen is None:
        mu, sd = X[tr].mean(0), X[tr].std(0) + 1e-9
        m = Ridge(alpha=1.).fit((X[tr] - mu) / sd, y[tr])
        g = X[tr, CP_FEATS.index("gap")]
        beta = float(-(g @ y[tr]) / (g @ g)) if (g @ g) > 0 else 0.
        model = {"mu": mu.tolist(), "sd": sd.tolist(), "coef": m.coef_.tolist(), "intercept": float(m.intercept_),
                 "f1_pull_beta": beta, "features": CP_FEATS}
    else:
        model = frozen
    mu, sd, coef = (np.array(model[k]) for k in ("mu", "sd", "coef"))
    pred = ((X - mu) / sd) @ coef + model["intercept"]
    pull = -model["f1_pull_beta"] * X[:, CP_FEATS.index("gap")]
    h = np.array([r["hour"] for r in rows])
    e_m, e_0, e_p = (pred - y) ** 2, y ** 2, (pull - y) ** 2
    res = {"n_train": int(tr.sum()), "n_test": int(te.sum()), "mse_model": float(e_m[te].mean()),
           "mse_no_change": float(e_0[te].mean()), "mse_f1_pull": float(e_p[te].mean()),
           "r2_vs_no_change": float(1 - e_m[te].mean() / e_0[te].mean()) if e_0[te].mean() > 0 else None,
           "improvement_vs_no_change": boot(e_0[te] - e_m[te], h[te]),
           "improvement_vs_f1_pull": boot(e_p[te] - e_m[te], h[te]), "coefficients": dict(zip(CP_FEATS, model["coef"]))}
    # economics: act only when the forecast beats the immediate round-trip loss of that side
    nets, hrs = [], []
    for r, pr, ok in zip(rows, pred, te):
        if not ok:
            continue
        side = "UP" if pr > 0 else "DOWN"
        rt = r["legs"].get(side + "_rt_now")
        leg = r["legs"].get(side)
        if rt is None or leg is None:
            continue
        if abs(pr) > -rt:  # the mid must move by more than what an immediate round trip loses
            nets.append(leg)
            hrs.append(r["hour"])
    res["round_trip_trades"] = {"n": len(nets), "net_per_usdt": boot(nets, hrs)}
    rt_all = [r["legs"].get("UP_rt_now") for r, ok in zip(rows, te) if ok and r["legs"].get("UP_rt_now") is not None]
    res["immediate_round_trip_loss_per_usdt_median"] = float(-np.median(rt_all)) if rt_all else None
    # the outcome view on the same rows: F1 vs the mid as a probability of Up
    clip = lambda p: np.clip(p, 1e-4, 1 - 1e-4)
    yy = np.array([r["y"] for r in rows])[te]
    ll = lambda p: float(-np.mean(yy * np.log(clip(p)) + (1 - yy) * np.log(1 - clip(p))))
    res["outcome_log_loss"] = {"f1": ll(np.array([r["p_up"] for r in rows])[te]),
                               "mid": ll(np.array([r["mid"] for r in rows])[te])}
    return res, model


def maker_study(signals, trades_of):
    """MK1 on entry signals [(hour, inst, side, t_s, book, y, taker_net_primary)]."""
    out = {}
    for name, sig in signals.items():
        nets = {k: {sc: [] for sc in PM.MAKER_SCENARIOS} for k in ("A", "B")}
        hours, filled, wins_f, waits, taker = [], {"A": 0, "B": 0}, {"A": [], "B": []}, [], []
        for hour, inst, side, t, book, y, tn in signals[name]:
            lim = PM.maker_limit(book, side)
            if lim is None:
                continue
            f = PM.maker_fill(lim, side, trades_of(inst), t * 1000)
            win = y if side == "UP" else 1 - y
            hours.append(hour)
            taker.append(tn)
            for k in ("A", "B"):
                for sc in PM.MAKER_SCENARIOS:
                    nets[k][sc].append(PM.maker_net(lim["px"], win, sc) if f[k] else 0.)
                if f[k]:
                    filled[k] += 1
                    wins_f[k].append(win)
            if f["A"]:
                waits.append((f["A"] - t * 1000) / 1000)
        n = len(hours)
        out[name] = {"signals": n, "label": "hypothetical queue model (B); A = trade printed through the limit",
                     "taker_same_signals_net_per_usdt": boot(taker, hours),
                     "win_rate_all_signals": float(np.mean([s[5] if s[2] == "UP" else 1 - s[5] for s in signals[name]]))
                     if signals[name] else None, "mean_wait_s_A": float(np.mean(waits)) if waits else None}
        for k in ("A", "B"):
            out[name][k] = {"fill_rate": filled[k] / n if n else None,
                            "win_rate_filled": float(np.mean(wins_f[k])) if wins_f[k] else None,
                            **{sc: boot(nets[k][sc], hours) for sc in PM.MAKER_SCENARIOS}}
    return out


def spread_study(srows):
    """SP1: spread by group, liquidity share and immediate round-trip cost (descriptive)."""
    if not srows:
        return {"n": 0}
    sp = np.array([r["spread"] for r in srows])
    out = {"n": len(srows), "median": float(np.median(sp)),
           "liquid_share": {str(c): float(np.mean(sp <= c + 1e-9)) for c in (.02, .05, .10, .20)}}
    for key in ("sym", "kind", "cls", "hour_utc", "vol_tercile"):
        g = {}
        for r in srows:
            g.setdefault(str(r[key]), []).append(r["spread"])
        out["by_" + key] = {k: {"n": len(v), "median": float(np.median(v)), "share_le_0.10": float(np.mean(np.array(v) <= .1))}
                            for k, v in sorted(g.items())}
    rt = [r["rt"] for r in srows if r["rt"] is not None]
    out["round_trip_loss_per_usdt"] = {"median": float(-np.median(rt)), "p25": float(-np.quantile(rt, .75)),
                                       "p75": float(-np.quantile(rt, .25))} if rt else None
    from scipy.stats import spearmanr
    vr = [(r["spread"], r["volr"], abs(r["z"])) for r in srows if r["volr"] is not None]
    if len(vr) > 50:
        a = np.array(vr)
        out["spearman_spread_volr"] = float(spearmanr(a[:, 0], a[:, 1]).statistic)
        out["spearman_spread_abs_z"] = float(spearmanr(a[:, 0], a[:, 2]).statistic)
    return out


def stake4_replay(exits):
    """DS4: half Kelly on the exploration lower bound of each managed policy (C1 engine signals)."""
    c1 = exits.get("C1_engine", {}).get("policies") or {}
    out = {}
    for k, e in c1.items():
        b = (e.get("primary") or {}).get("net_per_usdt")
        mu_low = b["ci90"][0] if b else None
        out[k] = {"mu_low": mu_low}
        amt, why = PM.stake4(10., 10., mu_low, .25, 100.)
        out[k].update(stake_at_10_usdt=amt, verdict="HOLD" if amt < 1 else "ENTER", reason=why)
    return out


def run(ev_p, idx_p, ws_p, micro_p, out_p, models_out=None):
    t_start = time.time()
    ev = sqlite3.connect(f"file:{ev_p}?mode=ro", uri=True, timeout=600)  # writers (ec42 index refresh) can hold the lock for minutes
    ix = sqlite3.connect(f"file:{idx_p}?mode=ro", uri=True, timeout=600)  # writers (ec42 index refresh) can hold the lock for minutes
    ws = sqlite3.connect(f"file:{ws_p}?mode=ro", uri=True, timeout=600)  # writers (ec42 index refresh) can hold the lock for minutes if ws_p != "-" else None
    mc = sqlite3.connect(f"file:{micro_p}?mode=ro", uri=True, timeout=600)  # writers (ec42 index refresh) can hold the lock for minutes if micro_p != "-" else None
    idx_by = {s: ec42.Index(ix, full) for s, full in ec42.SYMBOLS.items()}
    lo = min(i.t0 for i in idx_by.values()) * 1000 + 3_700_000
    hi = min(min(i.t0 + len(i.c) for i in idx_by.values()) * 1000, D["exploration_end_ms"])
    keep = lambda ms: ms < D["exploration_end_ms"]
    markets = [m for m in ec42.load_markets(ev, lo, hi)
               if ev.execute("SELECT 1 FROM books WHERE inst=? LIMIT 1", (m["inst"],)).fetchone()
               or (ws and ws.execute("SELECT 1 FROM books WHERE inst=? LIMIT 1", (m["inst"],)).fetchone())]
    bk, micro = ec43.Books(ev, ws), ec43.Micro(mc)

    def trades_of(inst):
        t = ev.execute("SELECT ts, px, sz FROM trades WHERE inst=?", (inst,)).fetchall()
        if ws:
            t += ws.execute("SELECT ts, px, sz FROM trades WHERE inst=?", (inst,)).fetchall()
        seen, out = set(), []
        for ts, px, sz in sorted(t):
            if (ts, px, sz) not in seen:  # REST and WebSocket archives overlap
                seen.add((ts, px, sz))
                out.append((ts, px, sz))
        return out

    exits = {c: [] for c in COHORTS}
    signals = {"C1_engine": [], "C3_f1_first": []}
    cprows, srows = [], []
    n_cp = n_fresh = 0
    for m in markets:
        rows = ec43.checkpoints([m], idx_by, bk, micro, keep)
        if not rows:
            continue
        rows.sort(key=lambda r: r["d"])
        books = [bk.at(m["inst"], r["t"] * 1000) if r["fresh"] else None for r in rows]
        n_cp += len(rows)
        n_fresh += sum(r["fresh"] for r in rows)
        dur = 300 if ec42.kind(m["series"]) == "5MIN" else 900
        for c, (i0, side) in cohort_entries(rows).items():
            res = manage(rows, books, i0, side, m["y"], dur)
            if res:
                exits[c].append((rows[i0]["hour"], rows[i0]["t"], res))
                if c in signals:
                    signals[c].append((rows[i0]["hour"], m["inst"], side, rows[i0]["t"], books[i0], m["y"],
                                       res["net"]["P0_hold"]["primary"]))
        cprows += price_rows(rows, books, m)
        for r, b in zip(rows, books):
            if r["fresh"] and r.get("spread") is not None and b:
                side = "UP" if r["p_up"] >= .5 else "DOWN"
                pos = PM.entry(b, side, ("primary",))
                rt = None
                if pos:
                    got, sold = PM.sale_value(PM.sell_levels(b, side), pos["primary"]["shares"])
                    rt = got - 1. if sold >= pos["primary"]["shares"] - 1e-9 else None
                srows.append({"spread": r["spread"], "sym": r["sym"], "kind": r["kind"], "cls": r["cls"],
                              "hour_utc": (r["t"] // 3600) % 24, "volr": r.get("volr"), "rt": rt,
                              "z": float(norm.ppf(min(max(r["p_up"], 1e-4), 1 - 1e-4)))})
    vr = sorted(r["volr"] for r in srows if r["volr"] is not None)
    q = (vr[len(vr) // 3], vr[2 * len(vr) // 3]) if len(vr) >= 3 else (0, 0)
    for r in srows:
        r["vol_tercile"] = "n/a" if r["volr"] is None else "low" if r["volr"] < q[0] else "mid" if r["volr"] < q[1] else "high"
    out = {"protocol": VERSION, "digest": digest(), "mode": "exploratory", "generated_ms": int(time.time() * 1000),
           "window_ms": [lo, hi], "contracts": len(markets), "checkpoints": n_cp, "fresh_checkpoints": n_fresh,
           "quote_hours": len({r["hour"] for r in cprows}) if cprows else 0,
           "exits": {c: summarise_exits(v) for c, v in exits.items()}}
    out["contract_price"], model = cp1(cprows)
    out["maker"] = maker_study(signals, trades_of)
    out["spread"] = spread_study(srows)
    out["stake4"] = stake4_replay(out["exits"])
    out["seconds"] = round(time.time() - t_start, 1)
    with open(out_p, "w") as f:
        json.dump(out, f, indent=1, default=float)
    if models_out and model:
        import hashlib
        frozen = {"CP1": model, "stake4_mu_low": {k: v["mu_low"] for k, v in out["stake4"].items()},
                  "_window_ms": [lo, hi], "_protocol": VERSION}
        frozen["_hash"] = hashlib.sha256(json.dumps(frozen, sort_keys=True).encode()).hexdigest()[:16]
        with open(models_out, "w") as f:
            json.dump(frozen, f, indent=1)
    return out


if __name__ == "__main__":
    run(*sys.argv[1:7])
