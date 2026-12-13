"""Stage 43 study (protocol ec43-v1): price bands, profit-to-risk entry, reversal and microstructure, entry timing.

  python -m research.predictive.ec43 EVENTS_DB INDEX_DB WS_DB MICRO_DB OUT_JSON [confirm SHADOW43_DB MODELS_JSON]

Exploration (default) uses contracts expiring before 16.12.2026 only; every number is EXPLORATORY. The confirmatory
mode scores contracts from 19.12.2026 with models fitted once on exploration and frozen in MODELS_JSON, and IE1 on the
live shadow decisions of the ec43 agent. The ec42-v2 confirmation window (16-19.12) is never read.
"""
import bisect
import hashlib
import json
import math
import sqlite3
import sys
import time

import numpy as np
from scipy.stats import norm

from research.predictive import ec42
from research.predictive import ec43entry as E
from research.predictive import ecsim42 as S
from research.predictive.protocol43 import PROTOCOL, VERSION, digest

D = PROTOCOL["data"]
RNG = np.random.default_rng(43)
RV = ["o_mom30", "o_mom120", "volr", "cross60", "range120", "o_resist", "o_support"]
MS1 = ["o_imb5", "o_micro_gap", "o_trade_imb", "o_cvd_z", "spot_spread", "spot_updates"]
MS2 = ["o_ec_imb5", "o_mid_gap", "ec_spread", "ec_updates30"]
lg = lambda p: math.log(min(max(p, 1e-4), 1 - 1e-4) / (1 - min(max(p, 1e-4), 1 - 1e-4)))


class Books:
    """Every contract book received (REST 5 s archive + WebSocket), looked up by receive time <= t."""

    def __init__(self, ev, ws):
        self.ev, self.ws, self.cache = ev, ws, {}
        self.sessions = ws.execute("SELECT connect_ms, alive_ms FROM sessions").fetchall() if ws else []

    def seq(self, inst):
        if inst not in self.cache:
            s = ec42.books_at(self.ev, inst) + (ec42.ws_books_at(self.ws, inst) if self.ws else [])
            s.sort(key=lambda x: x[0])
            self.cache = {inst: ([r for r, _ in s], [b for _, b in s])}  # one contract at a time keeps memory flat
        return self.cache[inst]

    def at(self, inst, t_ms):
        recv, books = self.seq(inst)
        i = bisect.bisect_right(recv, t_ms) - 1
        if i < 0:
            return None
        b = books[i]
        current = bool(b.get("ws")) and S.ws_current(self.sessions, recv[i], t_ms)
        if t_ms - recv[i] > S.QUOTE_MAX_AGE_MS and not current:
            return None
        updates = i - bisect.bisect_left(recv, t_ms - 30_000) + 1
        return {"recv_ms": recv[i], "bids": b.get("bids") or [], "asks": b.get("asks") or [], "current": current,
                "updates30": updates}


class Micro:
    """Spot per-second order book and trade aggregates (micro.sqlite3), dense by second."""

    def __init__(self, db):
        self.a = {}
        if db is None:
            return
        for s in ec42.SYMBOLS.values():
            rows = np.array(db.execute("SELECT sec, imb5, microprice, bid, ask, buy_vol, sell_vol, spread_bp, "
                                       "book_updates FROM seconds WHERE symbol=? ORDER BY sec", (s,)).fetchall(), float)
            if not len(rows):
                continue
            t0 = int(rows[0, 0])
            arr = np.full((int(rows[-1, 0]) - t0 + 1, 8), np.nan)
            arr[rows[:, 0].astype(int) - t0] = rows[:, 1:]
            self.a[s] = (t0, arr)

    def feats(self, symbol, t_s, sign):
        """Seconds t-31 .. t-2 (a second is complete and delivered one second after it ends)."""
        if symbol not in self.a:
            return None
        t0, arr = self.a[symbol]
        i, j = t_s - 31 - t0, t_s - 2 - t0
        if i < 0 or j >= len(arr):
            return None
        w = arr[i:j + 1]
        ok = ~np.isnan(w[:, 0])
        if ok.sum() < 20:
            return None
        w = w[ok]
        mid = (w[:, 2] + w[:, 3]) / 2
        buy, sell = np.nansum(w[:, 4]), np.nansum(w[:, 5])
        tot = buy + sell
        return {"o_imb5": sign * float(np.mean(w[:, 0])), "o_micro_gap": sign * float(np.mean((w[:, 1] / mid - 1) * 1e4)),
                "o_trade_imb": sign * float((buy - sell) / tot) if tot else 0.,
                "o_cvd_z": sign * float((buy - sell) / math.sqrt(tot)) if tot else 0.,
                "spot_spread": float(np.mean(w[:, 6])), "spot_updates": float(np.nansum(w[:, 7]))}


def index_feats(idx, t0, strike, x0, sd1):
    """Reversal features from index seconds <= t0, oriented so that positive means 'in the leader's favour'."""
    i = t0 - idx.t0
    c = idx.c
    if i < 600 or np.isnan(c[i - 600:i + 1]).sum() > 30 or sd1 <= 0:
        return None
    s = 1. if x0 >= 0 else -1.
    seg = c[i - 599:i + 1]
    seg = seg[~np.isnan(seg)]
    w60 = c[i - 59:i + 1]
    w60 = w60[~np.isnan(w60)]
    w120 = c[i - 119:i + 1]
    w120 = w120[~np.isnan(w120)]
    mom = lambda k: math.log(c[i] / c[i - k]) / (sd1 * math.sqrt(k)) if not np.isnan(c[i - k]) else 0.
    side = np.sign(np.log(w60 / strike))
    hi, lo = math.log(c[i] / seg.max()) / (sd1 * math.sqrt(600)), math.log(c[i] / seg.min()) / (sd1 * math.sqrt(600))
    return {"o_mom30": s * mom(30), "o_mom120": s * mom(120),
            "volr": float(math.sqrt(np.mean(idx.r[i - 59:i + 1] ** 2)) / sd1),
            "cross60": float(np.sum(side[1:] != side[:-1])),
            "range120": float(math.log(w120.max() / w120.min()) / (sd1 * math.sqrt(120))),
            "o_resist": hi if s > 0 else -lo, "o_support": lo if s > 0 else -hi}


def checkpoints(markets, idx_by, books, micro, keep):
    """Every fresh 10 s checkpoint of every contract: F1, both sides' costs, engine verdict and features."""
    cp = PROTOCOL["checkpoints"]
    out = []
    for m in markets:
        k = ec42.kind(m["series"])
        w = ec42.W(m["series"])
        dur = 300 if k == "5MIN" else 900
        usable = dur - w - 5
        idx = idx_by[m["sym"]]
        for d in range(cp["first_s"], usable + 1, cp["grid_s"]):
            t = m["start"] + d
            if not keep(t * 1000):
                continue
            t0 = t - 1
            i = t0 - idx.t0
            if i < 3600 or i >= len(idx.c) or np.isnan(idx.c[i]) or np.isnan(idx.v[i]):
                continue
            a = (m["exp"] - w) - t0
            sd1 = math.sqrt(idx.v[i])
            sd = sd1 * math.sqrt(ec42.var_units(a, w))
            x0 = math.log(idx.c[i] / m["strike"])
            p = float(norm.cdf(x0 / sd))
            bk = books.at(m["inst"], t * 1000)
            row = {"inst": m["inst"], "sym": m["sym"], "kind": k, "d": d, "t": t, "hour": t // 3600, "y": m["y"],
                   "p_up": p, "tau": m["exp"] - t, "cls": E.timing_class(d, usable), "fresh": bk is not None}
            if bk is None:
                out.append(row)
                continue
            s = 1. if x0 >= 0 else -1.
            row["side_cost"] = {sd_: S.all_in_cost(S.side_levels(bk, sd_), 1.) for sd_ in ("UP", "DOWN")}
            row["side_cost_sc"] = {sd_: {sc: S.all_in_cost(S.side_levels(bk, sd_), 1., sc) for sc in E.SCENARIOS}
                                   for sd_ in ("UP", "DOWN")}
            ev = E.evaluate(p, bk, row["tau"], 1e6, 1e6)  # flat study: capital large, only the per-share verdict counts
            best = ev.get("best")
            row.update(qualifies=bool(best and best["worst_ev_conservative"] >= E.EDGE), eng_side=ev["side"],
                       eng_reason=(ev["reasons"] or [""])[0])
            bid = float(bk["bids"][0][0]) if bk["bids"] else None
            ask = float(bk["asks"][0][0]) if bk["asks"] else None
            row["mid"] = (bid + ask) / 2 if bid is not None and ask is not None else None
            row["spread"] = ask - bid if row["mid"] is not None else None
            f = index_feats(idx, t0, m["strike"], x0, sd1)
            if f:
                row.update(f)
            bs = sum(float(x[1]) for x in bk["bids"][:5])
            as_ = sum(float(x[1]) for x in bk["asks"][:5])
            if row["mid"] is not None and bs + as_ > 0:
                row.update(o_ec_imb5=s * (bs - as_) / (bs + as_), o_mid_gap=s * (row["mid"] - p), ec_spread=row["spread"],
                           ec_updates30=float(bk["updates30"]))
            mf = micro.feats(ec42.SYMBOLS[m["sym"]], t, s)
            if mf:
                row.update(mf)
            row["lead_up"] = s > 0
            out.append(row)
    return out


def boot_mean(x, hours, reps=2000):
    x, hours = np.asarray(x, float), np.asarray(hours)
    if len(x) < 10:
        return None
    keys, inv = np.unique(hours, return_inverse=True)
    sums, cnt = np.bincount(inv, x), np.bincount(inv)
    draws = RNG.integers(0, len(keys), (reps, len(keys)))
    b = sums[draws].sum(1) / cnt[draws].sum(1)
    return {"mean": float(x.mean()), "ci90": [float(np.quantile(b, .05)), float(np.quantile(b, .95))],
            "p_le_0": float(np.mean(b <= 0)), "blocks": int(len(keys))}


def side_rows(cps):
    """One row per contract, side and timing class: the first fresh checkpoint in the class (PB1, FLB1)."""
    seen, out = set(), []
    for r in cps:
        if not r["fresh"]:
            continue
        for side in ("UP", "DOWN"):
            key = (r["inst"], side, r["cls"])
            c = r["side_cost"][side]
            if key in seen or c is None:
                continue
            seen.add(key)
            ps = r["p_up"] if side == "UP" else 1 - r["p_up"]
            y = r["y"] if side == "UP" else 1 - r["y"]
            out.append({"inst": r["inst"], "side": side, "cls": r["cls"], "cost": c, "y": y, "p": ps, "hour": r["hour"],
                        "spread": r["spread"], "sc": r["side_cost_sc"][side],
                        "f1_ok": all(v is not None and (ps - E.Z * E.SE) * (1 - S.FEES[k]["settlement_fee"]) - v >= E.EDGE
                                     for k, v in r["side_cost_sc"][side].items())})
    return out


def price_bands(rows):
    hours = (max(r["hour"] for r in rows) - min(r["hour"] for r in rows) + 1) if rows else 1
    out = {}
    for lo, hi in E.BANDS:
        name = E.band(lo + 1e-9)
        sub = [r for r in rows if E.band(r["cost"]) == name]
        if not sub:
            out[name] = {"n": 0}
            continue
        y = np.array([r["y"] for r in sub])
        cost = np.array([r["cost"] for r in sub])
        p = np.array([r["p"] for r in sub])
        blind = y / cost - 1  # net per 1 USDT if every share in the band were bought (primary fees)
        ok = [r for r in sub if r["f1_ok"]]
        out[name] = {"n": len(sub), "contracts": len({r["inst"] for r in sub}), "per_hour": len(sub) / hours,
                     "win_freq": float(y.mean()), "mean_cost": float(cost.mean()), "market_gap": float(y.mean() - cost.mean()),
                     "f1_mean_p": float(p.mean()), "f1_brier": float(np.mean((p - y) ** 2)),
                     "f1_accuracy": float(np.mean((p >= .5) == y)),
                     "wide_book_share": float(np.mean([(r["spread"] or 0) >= .8 for r in sub])),
                     "median_spread": float(np.median([r["spread"] for r in sub if r["spread"] is not None]))
                     if any(r["spread"] is not None for r in sub) else None,
                     "blind_net_per_usdt": boot_mean(blind, [r["hour"] for r in sub]),
                     "f1_selected": {"n": len(ok), **({"net_per_usdt_by_scenario": {
                         sc: boot_mean([r["y"] / r["sc"][sc] * (1 - S.FEES[sc]["settlement_fee"]) - 1 for r in ok],
                                       [r["hour"] for r in ok]) for sc in E.SCENARIOS}} if ok else {})}}
    return out


def flb(rows):
    """FLB1: slope of y on logit(cost); > 1 means cheap shares win less often than their price, dear ones more."""
    from sklearn.linear_model import LogisticRegression
    if len(rows) < 200:
        return {"n": len(rows), "status": "insufficient"}
    x = np.array([[lg(r["cost"])] for r in rows])
    y = np.array([r["y"] for r in rows])
    hours = np.array([r["hour"] for r in rows])
    fit = lambda xx, yy: LogisticRegression(C=1e6).fit(xx, yy)
    m = fit(x, y)
    keys, inv = np.unique(hours, return_inverse=True)
    slopes = []
    for _ in range(300):
        pick = RNG.integers(0, len(keys), len(keys))
        idx = np.concatenate([np.where(inv == k)[0] for k in pick])
        if len(set(y[idx])) == 2:
            slopes.append(fit(x[idx], y[idx]).coef_[0, 0])
    return {"n": len(rows), "intercept": float(m.intercept_[0]), "slope": float(m.coef_[0, 0]),
            "slope_ci90": [float(np.quantile(slopes, .05)), float(np.quantile(slopes, .95))],
            "p_slope_le_1": float(np.mean(np.array(slopes) <= 1))}


def engine_replay(cps, markets):
    """Flat 1 USDT, first qualifying checkpoint per contract, net per fee scenario; plus the stake-3 ledger replay and
    two accuracy-first reference policies (buy the favourite when p >= 0.85; ec42 MI4 rule)."""
    by_exp = {m["inst"]: m["exp"] for m in markets}
    trades = {}
    first_acc, first42 = {}, {}
    for r in sorted(cps, key=lambda r: r["t"]):
        if not r["fresh"]:
            continue
        if r["qualifies"] and r["inst"] not in trades:
            trades[r["inst"]] = r
        fav = "UP" if r["p_up"] >= .5 else "DOWN"
        pf = max(r["p_up"], 1 - r["p_up"])
        if pf >= .85 and r["inst"] not in first_acc and r["side_cost"][fav] is not None:
            first_acc[r["inst"]] = (r, fav)
        for side, ps in (("UP", r["p_up"]), ("DOWN", 1 - r["p_up"])):
            c = r["side_cost"][side]
            if c is not None and ps - 1.645 * .03 - c >= .02 and r["inst"] not in first42:
                first42[r["inst"]] = (r, side)

    def summarise(items):
        out = {}
        for sc in E.SCENARIOS:
            nets, wins, hours, costs = [], 0, [], []
            for r, side in items:
                c = r["side_cost_sc"][side][sc]
                if c is None:
                    continue
                win = r["y"] if side == "UP" else 1 - r["y"]
                nets.append(win / c * (1 - S.FEES[sc]["settlement_fee"]) - 1)
                wins += win
                hours.append(r["hour"])
                costs.append(c)
            out[sc] = {"trades": len(nets), "accuracy": wins / len(nets) if nets else None,
                       "mean_cost": float(np.mean(costs)) if costs else None,
                       "net_usdt_flat_1": float(np.sum(nets)) if nets else 0., "net_per_usdt": boot_mean(nets, hours)}
        return out

    eng = [(r, r["eng_side"]) for r in trades.values()]
    res = {"engine": summarise(eng), "accuracy_first_p085": summarise(list(first_acc.values())),
           "ec42_rule": summarise(list(first42.values()))}
    res["engine_by_timing"] = {c: summarise([x for x in eng if x[0]["cls"] == c]) for c in E.CLASSES}
    res["engine_by_band"] = {}
    for r, side in eng:
        res["engine_by_band"].setdefault(E.band(r["side_cost"][side]), []).append((r, side))
    res["engine_by_band"] = {b: summarise(v)["primary"] for b, v in sorted(res["engine_by_band"].items())}
    # stake 3.0 ledger replay in time order, positions settle at expiry
    cap = peak = 10.
    path, open_, events = [(None, cap)], [], []
    reasons = {}
    for r in sorted(trades.values(), key=lambda r: r["t"]):
        for o in [o for o in open_ if o["exp"] <= r["t"]]:
            cap += o["net"]
            peak = max(peak, cap)
            path.append((o["exp"], cap))
            open_.remove(o)
        side = r["eng_side"]
        ps = r["p_up"] if side == "UP" else 1 - r["p_up"]
        stake, why = E.stake3(cap, peak, ps - E.Z * E.SE, _levels(r, side), sum(o["stake"] for o in open_),
                              sum(o["sym"] == r["sym"] for o in open_))
        if stake <= 0:
            reasons[E.reason_key(why[0])] = reasons.get(E.reason_key(why[0]), 0) + 1
            continue
        c = r["side_cost_sc"][side]["primary"]
        win = r["y"] if side == "UP" else 1 - r["y"]
        net = stake * (win / c - 1)  # shortcut: 1-USDT cost used for the stake; the book walk at the stake is in the agent
        open_.append({"exp": by_exp[r["inst"]], "net": net, "stake": stake, "sym": r["sym"]})
        events.append({"t": r["t"], "stake": stake, "net": net})
    for o in sorted(open_, key=lambda o: o["exp"]):
        cap += o["net"]
        peak = max(peak, cap)
        path.append((o["exp"], cap))
    caps = [c for _, c in path]
    dd = max((max(caps[:i + 1]) - c) / max(caps[:i + 1]) for i, c in enumerate(caps))
    res["stake3_ledger"] = {"start": 10., "end": cap, "trades": len(events), "max_drawdown": dd,
                            "milestones_reached": sorted(E.milestones([(t, c) for t, c in path if t]).keys()),
                            "hold_reasons": reasons, "note": "replay of exploration checkpoints, hypothetical"}
    return res


def _levels(r, side):
    """The 1 USDT checkpoint keeps only the cost; the replay prices the stake at that cost (one synthetic level)."""
    c = r["side_cost"][side]
    return [(c - S.fee_per_share(c), 1e6)] if c else []


def feature_tests(cps, models=None):
    """RV1, MS1, MS2: logistic 'leader wins' with and without each feature block, one row per contract x timing class.
    Exploration: chronological 60/40 split with a 1 h purge. Confirmation: frozen models from exploration."""
    from sklearn.linear_model import LogisticRegression
    seen, rows = set(), []
    for r in sorted(cps, key=lambda r: r["t"]):
        if not r["fresh"] or "o_mom30" not in r or (r["inst"], r["cls"]) in seen:
            continue
        seen.add((r["inst"], r["cls"]))
        pl = r["p_up"] if r["lead_up"] else 1 - r["p_up"]
        rows.append({**r, "p_lead": pl, "y_lead": r["y"] if r["lead_up"] else 1 - r["y"], "l_lead": lg(pl)})
    out, fitted = {}, {}
    for name, cols in (("RV1", RV), ("MS1", MS1), ("MS2", MS2)):
        sub = [r for r in rows if all(c in r and r[c] is not None and np.isfinite(r[c]) for c in cols)]
        cell = {"rows": len(sub)}
        if len(sub) < 300 and models is None:
            out[name] = {**cell, "status": "insufficient (< 300 rows)"}
            continue
        X = np.array([[r["l_lead"]] + [r[c] for c in cols] for r in sub])
        y = np.array([r["y_lead"] for r in sub])
        h = np.array([r["hour"] for r in sub])
        if models is None:
            cut = sub[int(len(sub) * .6)]["t"]
            tr = np.array([r["t"] < cut - 3600 for r in sub])
            te = np.array([r["t"] >= cut for r in sub])
        else:
            tr, te = np.zeros(len(sub), bool), np.ones(len(sub), bool)
        if models is None:
            mu, sdv = X[tr].mean(0), X[tr].std(0) + 1e-9
            m = LogisticRegression(C=1.).fit((X[tr] - mu) / sdv, y[tr])
            base = LogisticRegression(C=1.).fit(X[tr][:, :1], y[tr])
            full = LogisticRegression(C=1.).fit((X - mu) / sdv, y)  # fitted on all exploration for freezing
            fitted[name] = {"cols": cols, "mu": mu.tolist(), "sd": sdv.tolist(), "coef": full.coef_[0].tolist(),
                            "intercept": float(full.intercept_[0])}
            pa = m.predict_proba((X[te] - mu) / sdv)[:, 1]
            pb = base.predict_proba(X[te][:, :1])[:, 1]
        else:
            f = models[name]
            mu, sdv, coef = np.array(f["mu"]), np.array(f["sd"]), np.array(f["coef"])
            pa = 1 / (1 + np.exp(-(((X - mu) / sdv) @ coef + f["intercept"])))
            pb = np.array([r["p_lead"] for r in sub])  # registered base: logit(F1) alone = F1
        yt = y[te]
        ll = lambda p: -(yt * np.log(np.clip(p, 1e-6, 1)) + (1 - yt) * np.log(np.clip(1 - p, 1e-6, 1)))
        pf1 = np.array([r["p_lead"] for r in sub])[te]
        cell.update(train=int(tr.sum()), test=int(te.sum()), log_loss_model=float(ll(pa).mean()),
                    log_loss_base=float(ll(pb).mean()), log_loss_f1=float(ll(pf1).mean()),
                    reversal_rate=float(1 - yt.mean()), mean_reversal_prob=float(1 - pa.mean()),
                    vs_base=ec42.block_boot_diff(ll(pb), ll(pa), h[te], 2000),
                    coef_std=dict(zip(["logit_f1"] + cols, (fitted.get(name) or models[name])["coef"])))
        # does a feature predict the outcome beyond F1, or only describe the move that already happened?
        resid = y - np.array([r["p_lead"] for r in sub])
        past = np.array([r["o_mom30"] for r in sub])
        cell["diagnostics"] = {c: {"corr_with_past_30s_move": float(np.corrcoef(X[:, i + 1], past)[0, 1]),
                                   "corr_with_outcome_residual": float(np.corrcoef(X[:, i + 1], resid)[0, 1])}
                               for i, c in enumerate(cols) if X[:, i + 1].std() > 0}
        out[name] = cell
    return out, fitted, rows


def ie1(shadow_p):
    """IE1: live ENTER decisions of the ec43 shadow agent in the confirmation window, net per USDT in each scenario."""
    db = sqlite3.connect(f"file:{shadow_p}?mode=ro", uri=True)
    rows = db.execute("SELECT dec_ms, stake, nets, outcome_win FROM decisions WHERE action='ENTER' AND status IN ('WIN','LOSS') "
                      "AND dec_ms>=?", (D["confirmation_start_ms"],)).fetchall()
    out = {"trades": len(rows), "required": D["confirmation_min"]["engine_trades_primary"]}
    for sc in E.SCENARIOS:
        x = [json.loads(n)[sc][0 if w else 1] / st for _, st, n, w in rows if json.loads(n).get(sc)]
        out[sc] = boot_mean(x, [r[0] // 3_600_000 for r in rows])
    out["passed"] = bool(len(rows) >= out["required"] and all(out[sc] and out[sc]["p_le_0"] < .05 for sc in E.SCENARIOS))
    return out


def run(ev_p, idx_p, ws_p, micro_p, out_p, confirm=False, shadow_p=None, models_p=None):
    t_start = time.time()
    ev = sqlite3.connect(f"file:{ev_p}?mode=ro", uri=True)
    ix = sqlite3.connect(f"file:{idx_p}?mode=ro", uri=True)
    ws = sqlite3.connect(f"file:{ws_p}?mode=ro", uri=True) if ws_p != "-" else None
    mc = sqlite3.connect(f"file:{micro_p}?mode=ro", uri=True) if micro_p != "-" else None
    idx_by = {s: ec42.Index(ix, full) for s, full in ec42.SYMBOLS.items()}
    lo = min(i.t0 for i in idx_by.values()) * 1000 + 3_700_000
    hi = min(i.t0 + len(i.c) for i in idx_by.values()) * 1000
    if confirm:
        keep = lambda ms: ms >= D["confirmation_start_ms"]
        lo = max(lo, D["confirmation_start_ms"])
    else:
        keep = lambda ms: ms < D["exploration_end_ms"]
        hi = min(hi, D["exploration_end_ms"])
    markets = [m for m in ec42.load_markets(ev, lo, hi)
               if ev.execute("SELECT 1 FROM books WHERE inst=? LIMIT 1", (m["inst"],)).fetchone()
               or (ws and ws.execute("SELECT 1 FROM books WHERE inst=? LIMIT 1", (m["inst"],)).fetchone())]
    cps = checkpoints(markets, idx_by, Books(ev, ws), Micro(mc), keep)
    fresh = [r for r in cps if r["fresh"]]
    sr = side_rows(cps)
    out = {"protocol": VERSION, "digest": digest(), "mode": "confirmatory" if confirm else "exploratory",
           "generated_ms": int(time.time() * 1000), "window_ms": [lo, hi], "contracts": len(markets),
           "checkpoints": len(cps), "fresh_checkpoints": len(fresh), "quote_coverage": len(fresh) / len(cps) if cps else None,
           "contracts_with_fresh_quote": len({r["inst"] for r in fresh}),
           "engine_verdicts": {}, "price_bands": price_bands(sr), "flb1": flb(sr)}
    for r in fresh:
        key = "ENTER-qualified" if r["qualifies"] else E.reason_key(r["eng_reason"])
        out["engine_verdicts"][key] = out["engine_verdicts"].get(key, 0) + 1
    out["economics"] = engine_replay(cps, markets)
    models = json.load(open(models_p)) if confirm and models_p else None
    out["features"], fitted, frows = feature_tests(cps, models)
    if not confirm and fitted:
        out["frozen_candidate_models"] = fitted
        out["frozen_candidate_hash"] = hashlib.sha256(json.dumps(fitted, sort_keys=True).encode()).hexdigest()[:16]
    if confirm:
        out["ie1"] = ie1(shadow_p) if shadow_p else {"status": "no shadow database given"}
        tests = [("FLB1", out["flb1"].get("p_slope_le_1"))] + [(k, out["features"][k]["vs_base"]["p_one_sided"])
                                                                for k in ("RV1", "MS1", "MS2") if "vs_base" in out["features"][k]]
        adj = ec42.holm([p for _, p in tests if p is not None])
        out["holm"] = dict(zip([k for k, p in tests if p is not None], adj))
    out["seconds"] = round(time.time() - t_start, 1)
    with open(out_p, "w") as f:
        json.dump(out, f, indent=1, default=float)
    return out


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) > 5 and a[5] == "confirm":
        run(*a[:5], confirm=True, shadow_p=a[6] if len(a) > 6 else None, models_p=a[7] if len(a) > 7 else None)
    else:
        run(*a[:5])
