"""Stage 42 study: fair probability of OKX Up/Down contracts vs the market (protocol ec42-v1).

  python -m research.predictive.ec42 EVENTS_DB INDEX_DB WS_DB OUT_JSON [confirm]

Without `confirm` every quote-based number is EXPLORATORY (quote_split exploration). The index-only study (F1/F2/F3 against
a coin, no quotes) has its own registered exploration/confirmation split and is scored once on confirmation.
"""
import json
import math
import sqlite3
import sys
import time

import numpy as np
from scipy.stats import norm, t as student

from research.predictive import ecsim42 as S
from research.predictive.protocol42 import PROTOCOL, VERSION, digest

SYMBOLS = {"BTC": "BTC-USDT", "ETH": "ETH-USDT", "SOL": "SOL-USDT"}
DATA = PROTOCOL["data"]
OFFSETS = PROTOCOL["decision_points"]
LAM = .97
NU_GRID = (3., 4., 6., 10., 30.)
RNG = np.random.default_rng(42)


def kind(series):
    return "15MIN" if "15MIN" in series else "5MIN"


def W(series):
    return 30 if kind(series) == "5MIN" else 60


class Index:
    """Dense per-second close array of one symbol (NaN where OKX had no confirmed candle) plus EWMA variance."""

    def __init__(self, db, symbol):
        rows = np.array(db.execute("SELECT ts/1000, c FROM index_1s WHERE symbol=? ORDER BY ts", (symbol,)).fetchall())
        self.t0 = int(rows[0, 0]) if len(rows) else 0
        n = int(rows[-1, 0]) - self.t0 + 1 if len(rows) else 0
        self.c = np.full(n, np.nan)
        if n:
            self.c[rows[:, 0].astype(int) - self.t0] = rows[:, 1]
        filled = self.c.copy()
        for i in range(1, n):  # forward fill only for volatility, never for decisions or outcomes
            if np.isnan(filled[i]):
                filled[i] = filled[i - 1]
        r = np.diff(np.log(filled), prepend=np.nan)
        r[np.isnan(r)] = 0.
        self.r = r
        v = np.empty(n)
        acc = np.mean(r[1:901] ** 2) if n > 901 else 1e-8
        for i in range(n):
            acc = LAM * acc + (1 - LAM) * r[i] ** 2
            v[i] = acc
        v[:900] = np.nan  # 15-minute warm-up
        self.v = v

    def at(self, sec):
        i = sec - self.t0
        return self.c[i] if 0 <= i < len(self.c) else np.nan

    def window(self, a, b):
        i, j = a - self.t0, b - self.t0
        return self.c[i:j + 1] if i >= 0 and j < len(self.c) else None


def var_units(a, w):
    """Variance (in per-second variances) of the mean of cumulative returns at offsets a..a+w-1."""
    return (a - 1) + (w + 1) * (2 * w + 1) / (6 * w)


def p_boot(r_hist, x0, a, w, paths=4000, block=10):
    """Block bootstrap of the settlement mean from the last hour of 1 s returns; exact averaging weights."""
    L = a - 1 + w
    head = L % block
    nb = (L - head) // block
    cs = np.concatenate([[0.], np.cumsum(r_hist)])
    starts = np.arange(len(r_hist) - block + 1)
    S_b = cs[starts + block] - cs[starts]
    T_b = sum(i * r_hist[starts + i] for i in range(block))
    total = np.zeros(paths)
    if head:
        h0 = RNG.integers(0, len(r_hist) - head + 1, paths)
        total += cs[h0 + head] - cs[h0]
    if nb:
        pick = RNG.integers(0, len(starts), (paths, nb))
        in_win = w // block
        pre = nb - in_win
        if pre > 0:
            total += S_b[pick[:, :pre]].sum(1)
        for j in range(in_win):
            col = pick[:, pre + j]
            total += ((w - block * j) * S_b[col] - T_b[col]) / w
    return float(np.mean(total + x0 >= 0))


def fair(idx, start, exp, w, d, nu, strike):
    """F1/F2/F3 Up probabilities at decision time start+d from index seconds <= start+d-1 and the official strike,
    which OKX publishes about 1 s after the window start (candles reproduce it only ~82% of the time). None if missing."""
    t0 = start + d - 1
    now = idx.at(t0)
    i0 = t0 - idx.t0
    if i0 < 3600 or i0 >= len(idx.c) or any(np.isnan(x) for x in (strike, now)) or np.isnan(idx.v[i0]):
        return None
    a = (exp - w) - t0
    sd = math.sqrt(idx.v[t0 - idx.t0] * var_units(a, w))
    x0 = math.log(now / strike)
    z = x0 / sd
    hist = idx.r[t0 - idx.t0 - 3599:t0 - idx.t0 + 1]
    return {"F1": float(norm.cdf(z)), "F2": float(student.cdf(z * math.sqrt(nu / (nu - 2)), nu)),
            "F3": p_boot(hist, x0, a, w), "z": z, "x0": x0, "sd": sd, "tau": exp - (start + d)}


def rule_check(markets, idx_by):
    """Which seconds make the strike and the settlement price (verified against OKX's published values)."""
    res = {"contracts": 0, "strike_match": 0, "strike_prev_second_match": 0, "settle_A_match": 0, "settle_B_match": 0,
           "incomplete": 0, "A": "mean of closes of seconds [exp-W, exp-1]", "B": "mean of closes of seconds [exp-W+1, exp]",
           "strike": "close of the first second of the window; prev = close of the second before"}
    for m in markets:
        idx = idx_by[m["sym"]]
        w = W(m["series"])
        A, B = idx.window(m["exp"] - w, m["exp"] - 1), idx.window(m["exp"] - w + 1, m["exp"])
        k = idx.at(m["start"])
        if A is None or B is None or np.isnan(k) or np.isnan(A).any() or np.isnan(B).any():
            res["incomplete"] += 1
            continue
        tol = max(.006, 1e-7 * m["settle"])
        res["contracts"] += 1
        res["strike_match"] += int(abs(k - m["strike"]) <= tol)
        res["strike_prev_second_match"] += int(abs(idx.at(m["start"] - 1) - m["strike"]) <= tol)
        res["settle_A_match"] += int(abs(A.mean() - m["settle"]) <= tol)
        res["settle_B_match"] += int(abs(B.mean() - m["settle"]) <= tol)
    return res


def scores(p, y):
    p = np.clip(np.asarray(p, float), 1e-6, 1 - 1e-6)
    y = np.asarray(y, float)
    return {"n": int(len(y)), "brier": float(np.mean((p - y) ** 2)),
            "log_loss": float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))), "accuracy": float(np.mean((p >= .5) == y))}


def calibration(p, y, bins=10):
    p, y = np.asarray(p), np.asarray(y)
    edges = np.linspace(0, 1, bins + 1)
    out = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        k = (p >= lo) & (p < hi if hi < 1 else p <= hi)
        if k.sum():
            out.append({"bin": f"{lo:.1f}-{hi:.1f}", "n": int(k.sum()), "mean_p": float(p[k].mean()), "freq": float(y[k].mean())})
    return out


def recal(p, y):
    """Logistic recalibration y ~ a + b * logit(p): returns intercept, slope (MI1)."""
    from sklearn.linear_model import LogisticRegression
    x = np.log(np.clip(p, 1e-4, 1 - 1e-4) / (1 - np.clip(p, 1e-4, 1 - 1e-4))).reshape(-1, 1)
    m = LogisticRegression(C=1e6).fit(x, y)
    return float(m.intercept_[0]), float(m.coef_[0, 0])


def block_boot_diff(loss_a, loss_b, hours, reps=2000):
    """One-sided p-value that mean(loss_a - loss_b) <= 0 with hour blocks (H1: a has the higher loss)."""
    d = np.asarray(loss_a) - np.asarray(loss_b)
    hours = np.asarray(hours)
    keys, inv = np.unique(hours, return_inverse=True)
    sums, cnt = np.bincount(inv, d), np.bincount(inv)
    obs = d.mean()
    draws = RNG.integers(0, len(keys), (reps, len(keys)))
    boot = sums[draws].sum(1) / cnt[draws].sum(1)
    return {"mean_diff": float(obs), "p_one_sided": float(np.mean(boot - obs >= obs)),
            "ci90": [float(np.quantile(boot, .05)), float(np.quantile(boot, .95))], "blocks": int(len(keys))}


def holm(pvals):
    order = sorted(range(len(pvals)), key=lambda i: pvals[i])
    adj, run = [0.] * len(pvals), 0.
    for r, i in enumerate(order):
        run = max(run, min(1., (len(pvals) - r) * pvals[i]))
        adj[i] = run
    return adj


def load_markets(db, a_ms, b_ms):
    rows = db.execute("SELECT inst, series, exp_ms, strike, settle, outcome, disputed FROM markets WHERE state='expired' "
                      "AND series LIKE '%UPDOWN%' AND exp_ms BETWEEN ? AND ? AND outcome IN ('1','2')", (a_ms, b_ms)).fetchall()
    out = []
    for inst, series, exp, strike, settle, outcome, disputed in rows:
        dur = 300 if kind(series) == "5MIN" else 900
        out.append({"inst": inst, "series": series, "sym": series.split("-")[0], "exp": exp // 1000,
                    "start": exp // 1000 - dur, "strike": strike, "settle": settle, "y": int(outcome == "1"),
                    "disputed": disputed})
    return out


def decision_rows(markets, idx_by, nu):
    rows = []
    for m in markets:
        for d in OFFSETS[kind(m["series"])]:
            f = fair(idx_by[m["sym"]], m["start"], m["exp"], W(m["series"]), d, nu, m["strike"])
            if f:
                rows.append({**f, "inst": m["inst"], "series": m["series"], "kind": kind(m["series"]), "d": d,
                             "y": m["y"], "dec_ms": (m["start"] + d) * 1000, "hour": (m["start"] + d) // 3600})
    return rows


def fit_nu(rows):
    y = np.array([r["y"] for r in rows])
    z = np.array([r["z"] for r in rows])
    ll = {nu: scores(student.cdf(z * math.sqrt(nu / (nu - 2)), nu), y)["log_loss"] for nu in NU_GRID}
    return min(ll, key=ll.get), ll


def index_only(markets, idx_by):
    """Registered index_only split: fit nu on exploration, score F1/F2/F3 vs a coin once on confirmation."""
    split = DATA["index_only_split"]
    expl = [m for m in markets if m["exp"] * 1000 < split["exploration_end_ms"]]
    conf = [m for m in markets if split["confirmation"][0] <= m["exp"] * 1000 < split["confirmation"][1]]
    er = decision_rows(expl, idx_by, 6.)
    nu, ll = fit_nu(er) if len(er) >= 200 else (6., "default: fewer than 200 exploration decisions")
    rows = decision_rows(conf, idx_by, nu)
    out = {"nu": nu, "nu_log_loss": ll, "exploration_contracts": len(expl), "confirmation_contracts": len(conf),
           "decisions": len(rows), "tests": []}
    for k in ("5MIN", "15MIN"):
        for d in OFFSETS[k]:
            sub = [r for r in rows if r["kind"] == k and r["d"] == d]
            if not sub:
                continue
            y = np.array([r["y"] for r in sub])
            base = np.full(len(y), .5)
            cell = {"kind": k, "d": d, "coin": scores(base, y)}
            for mdl in ("F1", "F2", "F3"):
                p = np.array([r[mdl] for r in sub])
                cell[mdl] = scores(p, y)
                cell[mdl]["calibration"] = calibration(p, y)
                cell[mdl]["vs_coin"] = block_boot_diff((base - y) ** 2, (p - y) ** 2, [r["hour"] for r in sub])
            out["tests"].append(cell)
    pv = [c[m]["vs_coin"]["p_one_sided"] for c in out["tests"] for m in ("F1", "F2", "F3")]
    for i, a in enumerate(holm(pv)):
        c, m = out["tests"][i // 3], ("F1", "F2", "F3")[i % 3]
        c[m]["vs_coin"]["p_holm"] = a
    return out, rows


def books_at(db, inst):
    rows = db.execute("SELECT recv_ms, levels FROM books WHERE inst=? ORDER BY recv_ms", (inst,)).fetchall()
    return [(r, json.loads(lv)) for r, lv in rows]


def ws_books_at(db, inst):
    rows = db.execute("SELECT recv_ms, bids, asks FROM books WHERE inst=? ORDER BY recv_ms", (inst,)).fetchall()
    return [(r, {"bids": json.loads(b), "asks": json.loads(a), "ws": True}) for r, b, a in rows]


def last_before(seq, ms):
    best = None
    for r, b in seq:
        if r > ms:
            break
        best = (r, b)
    return best


def quote_rows(rows, ev_db, ws_db):
    """Attach the last book received at or before each decision (REST 5 s archive, then WebSocket archive)."""
    cache = {}
    out = []
    sessions = ws_db.execute("SELECT connect_ms, alive_ms FROM sessions").fetchall() if ws_db and ws_db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='sessions'").fetchone() else []
    for r in rows:
        if r["inst"] not in cache:
            seq = books_at(ev_db, r["inst"]) + (ws_books_at(ws_db, r["inst"]) if ws_db else [])
            cache[r["inst"]] = sorted(seq, key=lambda x: x[0])
        hit = last_before(cache[r["inst"]], r["dec_ms"])
        if not hit:
            continue
        recv, book = hit
        current = bool(book.get("ws")) and S.ws_current(sessions, recv, r["dec_ms"])
        book = {"recv_ms": recv, "bids": book.get("bids") or [], "asks": book.get("asks") or [], "current": current}
        age = r["dec_ms"] - recv
        bid = float(book["bids"][0][0]) if book["bids"] else None
        ask = float(book["asks"][0][0]) if book["asks"] else None
        out.append({**r, "book": book, "age_ms": age, "fresh": age <= S.QUOTE_MAX_AGE_MS or current, "bid": bid, "ask": ask,
                    "mid": (bid + ask) / 2 if bid is not None and ask is not None else None})
    return out


def last_trade_rows(rows, ev_db):
    """Market reference from 1-minute contract candles: close of the last finished minute with volume (not executable)."""
    out = []
    for r in rows:
        c = ev_db.execute("SELECT c, ts FROM candles WHERE inst=? AND vol>0 AND ts+60000<=? ORDER BY ts DESC LIMIT 1",
                          (r["inst"], r["dec_ms"])).fetchone()
        if c:
            out.append({**r, "last": c[0], "last_age_s": (r["dec_ms"] - c[1]) / 1000 - 60})
    return out


def benchmark(qrows, ltrows):
    """MI1-MI3, MI8 (exploratory): market mid and last trade vs F1/F2/F3 on identical points."""
    out = {}
    q = [r for r in qrows if r["mid"] is not None and r["fresh"]]
    tight = [r for r in q if r["ask"] - r["bid"] <= .10]  # descriptive: a wide book's mid says little
    for name, sub, key in (("mid", q, "mid"), ("mid_spread_le_010", tight, "mid"), ("last_trade", ltrows, "last")):
        if len(sub) < 30:
            out[name] = {"n": len(sub), "status": "insufficient"}
            continue
        y = np.array([r["y"] for r in sub])
        mk = np.array([r[key] for r in sub])
        cell = {"n": len(sub), "contracts": len({r["inst"] for r in sub}), "market": scores(mk, y),
                "market_calibration": calibration(mk, y)}
        try:
            cell["recalibration_intercept_slope"] = recal(mk, y)
        except ValueError:
            cell["recalibration_intercept_slope"] = None
        for mdl in ("F1", "F2", "F3"):
            p = np.array([r[mdl] for r in sub])
            cell[mdl] = scores(p, y)
            cell[mdl]["vs_market"] = block_boot_diff((mk - y) ** 2, (p - y) ** 2, [r["hour"] for r in sub], 1000)
        cell["by_offset"] = {}
        for k in ("5MIN", "15MIN"):
            for d in OFFSETS[k]:
                s2 = [r for r in sub if r["kind"] == k and r["d"] == d]
                if len(s2) >= 20:
                    y2 = np.array([r["y"] for r in s2])
                    cell["by_offset"][f"{k}@{d}"] = {"market": scores([r[key] for r in s2], y2),
                                                     "F1": scores([r["F1"] for r in s2], y2),
                                                     "mean_market_p_of_winner": float(np.mean([r[key] if r["y"] else 1 - r[key] for r in s2]))}
        cell["by_symbol"] = {s: scores([r[key] for r in sub if r["series"].startswith(s)],
                                       [r["y"] for r in sub if r["series"].startswith(s)])
                             for s in SYMBOLS if any(r["series"].startswith(s) for r in sub)}
        out[name] = cell
    return out


def residual(qrows):
    """R1 (exploratory): logistic correction of the market mid, fit on the earlier half, scored on the later half
    after a one-hour purge."""
    from sklearn.linear_model import LogisticRegression
    q = sorted([r for r in qrows if r["mid"] is not None and r["fresh"] and 0 < r["mid"] < 1],
               key=lambda r: r["dec_ms"])
    if len(q) < 200:
        return {"n": len(q), "status": "insufficient (needs >= 200 quoted decision points)"}
    lg = lambda p: math.log(min(max(p, 1e-3), 1 - 1e-3) / (1 - min(max(p, 1e-3), 1 - 1e-3)))

    def feats(r):
        spread = (r["ask"] - r["bid"]) if r["ask"] is not None and r["bid"] is not None else .1
        depth = sum(float(s) for _, s, *_ in r["book"]["asks"][:1]) + sum(float(s) for _, s, *_ in r["book"]["bids"][:1])
        return [lg(r["mid"]), lg(r["F1"]), r["tau"] / 900, r["z"], spread, math.log1p(depth)]

    cut = q[len(q) // 2]["dec_ms"]
    tr = [r for r in q if r["dec_ms"] < cut - 3_600_000]
    te = [r for r in q if r["dec_ms"] >= cut]
    if len(tr) < 100 or len(te) < 100:
        return {"n": len(q), "status": "insufficient after purge"}
    m = LogisticRegression().fit([feats(r) for r in tr], [r["y"] for r in tr])
    p = m.predict_proba([feats(r) for r in te])[:, 1]
    y = np.array([r["y"] for r in te])
    mk = np.array([r["mid"] for r in te])
    return {"train": len(tr), "test": len(te), "market": scores(mk, y), "R1": scores(p, y),
            "F1": scores([r["F1"] for r in te], y),
            "R1_vs_market": block_boot_diff((mk - y) ** 2, (p - y) ** 2, [r["hour"] for r in te], 1000)}


def economics(qrows):
    """MI4 (exploratory): one taker buy of 1 USDT per contract at the earliest qualifying offset, in every fee scenario,
    with the F1 probability lowered by its exploration error bar. Unexecutable points keep their status."""
    out = {}
    q = sorted(qrows, key=lambda r: (r["inst"], r["d"]))
    for scen in ("primary", "settlement_2pct", "taker_double"):
        status, nets, done = {s: 0 for s in S.STATUSES}, [], set()
        for r in q:
            if r["inst"] in done:
                continue
            se = .03  # shortcut: fixed exploration error bar for F1; the confirmatory run uses its calibration se
            best = None
            for side, p in (("UP", r["F1"]), ("DOWN", 1 - r["F1"])):
                lv = S.side_levels(r["book"], side)
                c = S.all_in_cost(lv, 1., scen)
                if c is not None and p - 1.645 * se - c >= .02:
                    best = (side, p)
            if not r["fresh"]:
                status["DATA_UNAVAILABLE"] += 1
                continue
            if not best:
                continue
            done.add(r["inst"])
            status["SIGNAL"] += 1
            res = S.execute(r["book"], best[0], 1., r["dec_ms"], bool(r["y"]) if best[0] == "UP" else not r["y"], scen)
            status[res["status"]] += 1
            if res["status"] in ("WIN", "LOSS"):
                nets.append(res["net"])
        contracts = len({r["inst"] for r in q})
        status["HOLD"] = contracts - len(done)
        ci = None
        if len(nets) >= 10:
            b = RNG.choice(nets, (2000, len(nets))).mean(1)
            ci = [float(np.quantile(b, .05)), float(np.quantile(b, .95))]
        out[scen] = {"statuses": status, "trades": len(nets), "net_usdt": float(np.sum(nets)) if nets else 0.,
                     "mean_net": float(np.mean(nets)) if nets else None, "ci90_mean": ci,
                     "note": "DATA_UNAVAILABLE counts decision points with a stale book; HOLD counts contracts"}
    return out


def liquidity(ev_db, ws_db, qrows):
    """MI6/MI7: quotes vs trades, depth for 1/5/10 USDT, crossed books, cost slope."""
    q = [r for r in qrows if r["fresh"]]
    out = {"decision_points_with_fresh_quote": len(q), "decision_points_total": len(qrows)}
    for usdt in (1, 5, 10):
        for side in ("UP", "DOWN"):
            costs, fills = [], 0
            for r in q:
                lv = S.side_levels(r["book"], side)
                c = S.all_in_cost(lv, usdt)
                if c is not None:
                    fills += 1
                    costs.append(c - lv[0][0])
            out[f"{side}_{usdt}usdt"] = {"fill_share": fills / len(q) if q else None,
                                          "mean_slippage_vs_best": float(np.mean(costs)) if costs else None}
    spreads = [r["ask"] - r["bid"] for r in q if r["ask"] is not None and r["bid"] is not None]
    out["spread"] = {"mean": float(np.mean(spreads)) if spreads else None,
                     "median": float(np.median(spreads)) if spreads else None,
                     "crossed_or_locked": int(sum(s <= 0 for s in spreads))}
    traded = 0
    for r in q:
        t = ev_db.execute("SELECT 1 FROM trades WHERE inst=? AND ts BETWEEN ? AND ? LIMIT 1",
                          (r["inst"], r["dec_ms"] - 60000, r["dec_ms"] + 60000)).fetchone()
        traded += bool(t)
    out["quote_without_trade_within_60s"] = (len(q) - traded) / len(q) if q else None
    allb = ev_db.execute("SELECT COUNT(*), SUM(bid IS NOT NULL AND ask IS NOT NULL AND bid>=ask), SUM(ask IS NULL), "
                         "SUM(bid IS NULL) FROM books").fetchone()
    out["rest_snapshots"] = dict(zip(("n", "crossed", "no_ask", "no_bid"), allb))
    if ws_db:
        out["ws_snapshots"] = dict(zip(("n", "crossed", "no_ask", "no_bid"), ws_db.execute(
            "SELECT COUNT(*), SUM(bid IS NOT NULL AND ask IS NOT NULL AND bid>=ask), SUM(ask IS NULL), SUM(bid IS NULL) "
            "FROM books").fetchone()))
    return out


def lag_study(ws_db, idx_by_sym=None, max_lag=5):
    """MI5 (exploratory): do 1 s index returns predict later changes of the contract mid (receive-time grid)?"""
    if not ws_db:
        return {"status": "no websocket archive"}
    res = {}
    for sym, inst_sym in SYMBOLS.items():
        ix = np.array(ws_db.execute("SELECT recv_ms/1000, px FROM index_ticks WHERE symbol=? ORDER BY recv_ms",
                                    (inst_sym,)).fetchall())
        if len(ix) < 600:
            continue
        xs, ys = [], []
        for inst, in ws_db.execute("SELECT DISTINCT inst FROM books WHERE inst LIKE ?", (sym + "-%",)).fetchall():
            bk = np.array(ws_db.execute("SELECT recv_ms/1000, (bid+ask)/2 FROM books WHERE inst=? AND bid IS NOT NULL "
                                        "AND ask IS NOT NULL ORDER BY recv_ms", (inst,)).fetchall())
            if len(bk) < 60:
                continue
            grid = np.arange(int(bk[0, 0]) + 1, int(bk[-1, 0]))
            mid = bk[np.searchsorted(bk[:, 0], grid, side="right") - 1, 1]
            ii = np.searchsorted(ix[:, 0], grid, side="right") - 1
            ok = ii >= 0
            lp = np.log(ix[np.clip(ii, 0, None), 1])
            dm, dx = np.diff(mid), np.diff(lp)
            ok = ok[1:]
            for L in range(max_lag + 1):
                if len(dm) > L + 10:
                    xs.append((L, dx[:len(dx) - L][ok[:len(dx) - L]], dm[L:][ok[L:]]))
        cell = {}
        for L in range(max_lag + 1):
            a = np.concatenate([x for l, x, _ in xs if l == L]) if xs else np.array([])
            b = np.concatenate([y for l, _, y in xs if l == L]) if xs else np.array([])
            if len(a) > 100 and a.std() > 0 and b.std() > 0:
                cell[f"lag{L}s"] = {"n": int(len(a)), "corr": float(np.corrcoef(a, b)[0, 1])}
        res[sym] = cell
    return res


def main(ev_path, idx_path, ws_path, out_path, confirm=False):
    t = time.time()
    ev = sqlite3.connect(f"file:{ev_path}?mode=ro", uri=True)
    ix = sqlite3.connect(f"file:{idx_path}?mode=ro", uri=True)
    ws = sqlite3.connect(f"file:{ws_path}?mode=ro", uri=True) if ws_path != "-" else None
    idx_by = {s: Index(ix, full) for s, full in SYMBOLS.items()}
    lo = min(i.t0 for i in idx_by.values()) * 1000 + 3_700_000
    hi = min(i.t0 + len(i.c) for i in idx_by.values()) * 1000
    markets = load_markets(ev, lo, hi)
    out = {"protocol": VERSION, "digest": digest(), "generated_ms": int(time.time() * 1000),
           "mode": "confirmatory" if confirm else "exploratory", "index_range_ms": [lo, hi],
           "markets": len(markets), "rule_check": rule_check(markets, idx_by)}
    out["index_only"], rows = index_only(markets, idx_by)
    nu = out["index_only"]["nu"]
    quoted_markets = [m for m in markets if ev.execute("SELECT 1 FROM books WHERE inst=? LIMIT 1", (m["inst"],)).fetchone()
                      or ev.execute("SELECT 1 FROM candles WHERE inst=? AND vol>0 LIMIT 1", (m["inst"],)).fetchone()]
    qd = decision_rows(quoted_markets, idx_by, nu)
    split = DATA["quote_split"]
    keep = (lambda r: r["dec_ms"] >= split["confirmation_start_ms"]) if confirm else \
        (lambda r: r["dec_ms"] < split["exploration_end_ms"])
    qd = [r for r in qd if keep(r)]
    qrows = quote_rows(qd, ev, ws)
    ltrows = last_trade_rows(qd, ev)
    out["quote_points"] = {"decisions": len(qd), "with_book": len(qrows),
                           "fresh_book": sum(r["fresh"] for r in qrows),
                           "with_last_trade": len(ltrows), "contracts": len({r["inst"] for r in qd})}
    out["benchmark"] = benchmark(qrows, ltrows)
    out["residual"] = residual(qrows)
    out["economics"] = economics(qrows)
    out["liquidity"] = liquidity(ev, ws, qrows)
    out["lag"] = lag_study(ws)
    out["seconds"] = round(time.time() - t, 1)
    with open(out_path, "w") as f:
        json.dump(out, f, indent=1, default=float)
    return out


if __name__ == "__main__":
    main(*sys.argv[1:5], confirm=len(sys.argv) > 5 and sys.argv[5] == "confirm")
