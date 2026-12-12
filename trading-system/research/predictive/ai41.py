"""Stage 41 model study (protocol ai41-v1): sequence networks, a pretrained forecaster, HMM regimes and a
mixture of experts against the stage 38 recipes, walk-forward on one panel, one fold at a time with checkpoints.

    python -m research.predictive.ai41 DATA_ROOT OUT_DIR FOLDS [MODELS] [CHRONOS_DIR]
FOLDS like 0-10; MODELS list joined by + or , (default: all). Each fold is written to OUT_DIR/fold-N.pkl and skipped if present.
"""
import os
import pickle
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

from research.predictive import research as R
from research.predictive.features import ALL_FEATURES, FAMILIES, HORIZONS, MINUTE

SEED = 41
H = len(HORIZONS)
SEQ = 60
CHANNELS = ["lag0", "delta1", "volume_z", "trade_intensity", "atr_rel", "bb_pos", "rsi", "venue_lead1", "peer_roc5"]
FLOW = set(FAMILIES["flow"]) | {"delta1"}
CROSS = set(FAMILIES["cross"]) | {"peer_roc5", "venue_lead1"}
CLASSIC = ("logistic", "random_forest", "catboost")
NETS = ("n1_gru", "n1_tab", "n1_noflow", "n1_nopeer", "n2_gru_single", "n3_tcn")
ALL_MODELS = ("always_up", "trend") + CLASSIC + NETS + ("p1_chronos", "r1_hmm_rf", "m1_moe")
SINGLE_H = (6, 10, 15)
POLICIES = ("adaptive", "adaptive_per_minute", "h6", "h10", "h15", "event_adaptive", "index_rules_adaptive")
HMM_INPUTS = ["roc15", "rv15", "volume_z", "adx"]
EXPERT_FAMILIES = ("trend", "momentum", "volatility", "flow", "structure", "cross")


# ---------- panel ----------
def load(root):
    panel = R.load_panel(root)
    root = Path(root)
    for s in R.SYMBOLS:
        okx = pd.read_parquet(root / f"okx-{s}.parquet").set_index("ts")
        sel = panel.symbol == s
        opn = okx["open"].reindex(panel.loc[sel, "ts"].to_numpy()).to_numpy()
        panel.loc[sel, "close"] = okx["close"].reindex(panel.loc[sel, "ts"].to_numpy()).to_numpy()
        ts = panel.loc[sel, "ts"].to_numpy()
        assert (np.diff(ts) == MINUTE).all(), "panel must be a full minute grid per symbol"
        entry = np.r_[opn[1:], np.nan]
        atr = panel.loc[sel, "atr_rel"].to_numpy(float)
        for h in HORIZONS:
            ex = np.r_[opn[1 + h:], np.full(1 + h, np.nan)]
            panel.loc[sel, f"ret{h}"] = (np.log(ex / entry) / np.where(atr > 0, atr, np.nan)).astype("float32")
    return panel


def symbol_starts(panel):
    starts = np.zeros(len(panel), np.int64)
    for s in R.SYMBOLS:
        idx = np.flatnonzero(panel.symbol.to_numpy() == s)
        starts[idx] = idx[0]
    return starts


# ---------- simulation ----------
def sim(ts, p, y, flat, pflat, allowed, payout=R.PAYOUT, per_minute=False, mask=None, tie_up=False):
    """One account, one open contract; same trade tuples as research.simulate."""
    pf = pflat
    if tie_up:  # documented index rule: settlement >= strike resolves Up
        up_win, down_win = p * (1 - pf) + pf, (1 - p) * (1 - pf)
        up = up_win >= down_win
        win = np.where(up, up_win, down_win)
        lose = 1 - win
    else:
        up = p >= .5
        win = np.maximum(p, 1 - p) * (1 - pf)
        lose = (1 - np.maximum(p, 1 - p)) * (1 - pf)
    ev = payout * win - lose
    keep = np.zeros(H, bool)
    keep[allowed] = True
    ok = keep[None, None, :] & np.isfinite(ev) & (ev > R.EV_MIN)
    if mask is not None:
        ok &= mask
    rank = np.where(ok, ev / np.array(HORIZONS)[None, None, :] if per_minute else ev, -np.inf).reshape(len(ts), -1)
    best = rank.argmax(axis=1)
    has = np.isfinite(rank.max(axis=1))
    trades, busy = [], -1
    for t in np.flatnonzero(has):
        if t < busy:
            continue
        s, hi = divmod(best[t], H)
        u = bool(up[t, s, hi])
        if flat[t, s, hi]:
            r = (payout if u else -1.) if tie_up else 0.
        elif np.isnan(y[t, s, hi]):
            r = np.nan
        else:
            r = payout if (y[t, s, hi] == 1) == u else -1.
        trades.append((int(ts[t]), int(s), HORIZONS[hi], float(ev[t, s, hi]), float(r), u))
        busy = t + HORIZONS[hi]
    return trades


# ---------- networks ----------
def _torch():
    import torch
    torch.set_num_threads(int(os.environ.get("THREADS", "3")))
    torch.manual_seed(SEED)
    return torch


def build_net(kind, n_ch, n_static, horizons):
    torch = _torch()
    nn = torch.nn
    n_h = len(horizons)

    class Net(nn.Module):
        def __init__(self):
            super().__init__()
            self.kind = kind
            seq_dim = 0
            if kind == "gru":
                self.seq = nn.GRU(n_ch, 64, batch_first=True)
                seq_dim = 64
            elif kind == "tcn":
                layers, c_in = [], n_ch
                for d in (1, 2, 4, 8):
                    layers += [nn.ConstantPad1d((2 * d, 0), 0.), nn.Conv1d(c_in, 32, 3, dilation=d), nn.ReLU()]
                    c_in = 32
                self.seq = nn.Sequential(*layers)
                seq_dim = 32
            self.head = nn.Sequential(nn.Linear(seq_dim + n_static, 128), nn.ReLU(), nn.Dropout(.1),
                                      nn.Linear(128, 5 * n_h))

        def forward(self, xs, xt):
            if self.kind == "gru":
                z = self.seq(xs)[0][:, -1]
                z = torch.cat([z, xt], 1)
            elif self.kind == "tcn":
                z = self.seq(xs.transpose(1, 2))[:, :, -1]
                z = torch.cat([z, xt], 1)
            else:
                z = xt
            return self.head(z).view(-1, 5, n_h)  # up logit, q10, q50, q90, strong logit

    return Net()


def pinball(pred, target, q, torch):
    d = target - pred
    return torch.maximum(q * d, (q - 1) * d)


def train_net(kind, xs_tr, xt_tr, tg_tr, xs_ca, xt_ca, tg_ca, horizons, epochs=8, patience=2):
    torch = _torch()
    net = build_net(kind, xs_tr.shape[2], xt_tr.shape[1], horizons)
    opt = torch.optim.Adam(net.parameters(), 1e-3)
    T = lambda a: torch.from_numpy(np.ascontiguousarray(a, np.float32))
    xs_tr, xt_tr, xs_ca, xt_ca = T(xs_tr), T(xt_tr), T(xs_ca), T(xt_ca)
    tg_tr = {k: T(v) for k, v in tg_tr.items()}
    tg_ca = {k: T(v) for k, v in tg_ca.items()}
    bce = torch.nn.functional.binary_cross_entropy_with_logits

    def loss(out, tg, only_up=False):
        m = tg["up_mask"]
        l_up = (bce(out[:, 0], tg["up"], reduction="none") * m).sum() / m.sum().clamp(min=1)
        if only_up:
            return l_up
        rm = tg["ret_mask"]
        l_q = sum((pinball(out[:, i], tg["ret"], q, torch) * rm).sum() for i, q in ((1, .1), (2, .5), (3, .9)))
        l_q = l_q / rm.sum().clamp(min=1)
        l_s = (bce(out[:, 4], tg["strong"], reduction="none") * rm).sum() / rm.sum().clamp(min=1)
        return l_up + .5 * l_q + .5 * l_s

    best, best_state, bad = np.inf, None, 0
    g = torch.Generator().manual_seed(SEED)
    for _ in range(epochs):
        net.train()
        for b in torch.randperm(len(xt_tr), generator=g).split(512):
            opt.zero_grad()
            loss(net(xs_tr[b], xt_tr[b]), {k: v[b] for k, v in tg_tr.items()}).backward()
            opt.step()
        net.eval()
        with torch.no_grad():
            val = float(sum(loss(net(xs_ca[b], xt_ca[b]), {k: v[b] for k, v in tg_ca.items()}, True) * len(b)
                            for b in torch.arange(len(xt_ca)).split(4096)) / len(xt_ca))
        if val < best - 1e-5:
            best, bad = val, 0
            best_state = {k: v.clone() for k, v in net.state_dict().items()}
        else:
            bad += 1
            if bad >= patience:
                break
    net.load_state_dict(best_state)
    return net


def net_predict(net, xs, xt):
    torch = _torch()
    net.eval()
    with torch.no_grad():
        out = [net(torch.from_numpy(xs[i:i + 4096]), torch.from_numpy(xt[i:i + 4096])).numpy()
               for i in range(0, len(xt), 4096)]
    return np.concatenate(out)


class Inputs:
    """Standardised sequence and static inputs, fitted on the training rows of one fold."""

    def __init__(self, panel, starts, tr_idx, channels, static):
        self.panel, self.starts, self.channels, self.static = panel, starts, channels, static
        ch = panel[channels].to_numpy(np.float32)
        self.ch_mu, self.ch_sd = np.nanmean(ch[tr_idx], 0), np.nanstd(ch[tr_idx], 0) + 1e-6
        self.ch = np.nan_to_num((ch - self.ch_mu) / self.ch_sd).astype(np.float32)
        st = panel[static].to_numpy(np.float32)
        self.st_mu, self.st_sd = np.nanmean(st[tr_idx], 0), np.nanstd(st[tr_idx], 0) + 1e-6
        self.st = np.nan_to_num((st - self.st_mu) / self.st_sd).astype(np.float32)

    def get(self, idx):
        lag = np.arange(SEQ - 1, -1, -1)
        rows = idx[:, None] - lag[None, :]
        valid = rows >= self.starts[idx][:, None]
        xs = self.ch[np.where(valid, rows, idx[:, None])] * valid[:, :, None]
        return xs.astype(np.float32), self.st[idx]


def targets(panel, idx, horizons):
    up = np.stack([panel[f"y{h}"].to_numpy(float)[idx] for h in horizons], 1)
    ret = np.stack([panel[f"ret{h}"].to_numpy(float)[idx] for h in horizons], 1)
    return {"up": np.nan_to_num(up), "up_mask": np.isfinite(up).astype(float),
            "ret": np.nan_to_num(ret), "ret_mask": np.isfinite(ret).astype(float),
            "strong": (np.abs(np.nan_to_num(ret)) > 1.5).astype(float)}


def run_net(name, panel, starts, tr, ca, te):
    kind = {"n1_gru": "gru", "n1_tab": "tab", "n1_noflow": "gru", "n1_nopeer": "gru", "n2_gru_single": "gru",
            "n3_tcn": "tcn"}[name]
    channels, static = list(CHANNELS), list(ALL_FEATURES)
    if name == "n1_noflow":
        channels, static = [c for c in channels if c not in FLOW], [c for c in static if c not in FLOW]
    if name == "n1_nopeer":
        channels, static = [c for c in channels if c not in CROSS], [c for c in static if c not in CROSS]
    inp = Inputs(panel, starts, tr, channels, static)
    groups = [[h] for h in SINGLE_H] if name == "n2_gru_single" else [list(HORIZONS)]
    p = np.full((len(te), H), np.nan)
    dist = {k: np.full((len(te), H), np.nan) for k in ("q10", "q50", "q90", "strong")}
    xs_tr, xt_tr = inp.get(tr)
    xs_ca, xt_ca = inp.get(ca)
    xs_te, xt_te = inp.get(te)
    for hs in groups:
        net = train_net(kind, xs_tr, xt_tr, targets(panel, tr, hs), xs_ca, xt_ca, targets(panel, ca, hs), hs)
        out_ca, out_te = net_predict(net, xs_ca, xt_ca), net_predict(net, xs_te, xt_te)
        for j, h in enumerate(hs):
            hi = HORIZONS.index(h)
            yc = panel[f"y{h}"].to_numpy(float)[ca]
            raw_ca = 1 / (1 + np.exp(-out_ca[:, 0, j]))
            ok = np.isfinite(yc)
            ab = R.platt(raw_ca[ok], yc[ok].astype(int))
            p[:, hi] = R.apply_platt(1 / (1 + np.exp(-out_te[:, 0, j])), ab)
            for k, i in (("q10", 1), ("q50", 2), ("q90", 3)):
                dist[k][:, hi] = out_te[:, i, j]
            dist["strong"][:, hi] = 1 / (1 + np.exp(-out_te[:, 4, j]))
    return p, dist


# ---------- pretrained forecaster ----------
def run_chronos(path, panel, starts, idx_list, ctx=512, batch=256):
    import torch
    from chronos import BaseChronosPipeline
    torch.set_num_threads(int(os.environ.get("THREADS", "3")))
    pipe = BaseChronosPipeline.from_pretrained(path, device_map="cpu", torch_dtype=torch.float32)
    logc = np.log(panel["close"].to_numpy(float))
    levels = [.1, .2, .3, .4, .5, .6, .7, .8, .9]
    outs = []
    for idx in idx_list:
        p = np.full((len(idx), H), np.nan)
        for i in range(0, len(idx), batch):
            b = idx[i:i + batch]
            rows = b[:, None] - np.arange(ctx - 1, -1, -1)[None, :]
            rows = np.maximum(rows, starts[b][:, None])
            x = (logc[rows] - logc[b][:, None]) * 1e4  # basis points relative to the decision minute
            x = np.where(np.isfinite(x), x, 0.)
            q, _ = pipe.predict_quantiles(torch.tensor(x, dtype=torch.float32), prediction_length=max(HORIZONS),
                                          quantile_levels=levels)
            q = q.numpy()  # (B, 15, 9)
            for hi, h in enumerate(HORIZONS):
                qs = q[:, h - 1, :]
                below = np.array([np.interp(0., np.sort(r), levels, left=.05, right=.95) for r in qs])
                p[i:i + len(b), hi] = 1 - below
        outs.append(p)
    return outs


# ---------- regimes and experts ----------
def hmm_filter(panel, starts, fit_idx, upto):
    """4-state Gaussian HMM fitted on the training minutes; forward-filtered state probabilities (no smoothing)
    for every row of each symbol up to index `upto` (exclusive per symbol is handled by the caller)."""
    from hmmlearn.hmm import GaussianHMM
    from scipy.special import logsumexp
    X = panel[HMM_INPUTS].to_numpy(float)
    mu, sd = np.nanmean(X[fit_idx], 0), np.nanstd(X[fit_idx], 0) + 1e-9
    Z = (X - mu) / sd
    sym = panel.symbol.to_numpy()
    seqs, lengths = [], []
    for s in R.SYMBOLS:
        f = fit_idx[sym[fit_idx] == s]
        z = Z[f]
        z = z[np.isfinite(z).all(1)]
        seqs.append(z)
        lengths.append(len(z))
    model = GaussianHMM(4, covariance_type="diag", n_iter=30, random_state=SEED).fit(np.vstack(seqs), lengths)
    probs = np.full((len(panel), 4), np.nan)
    logA = np.log(model.transmat_ + 1e-300)
    for s in R.SYMBOLS:
        idx = np.flatnonzero(sym == s)
        idx = idx[idx >= fit_idx[sym[fit_idx] == s].min()]
        idx = idx[idx < upto[s]]
        z = Z[idx]
        ok = np.isfinite(z).all(1)
        ll = np.zeros((len(idx), 4))
        ll[ok] = model._compute_log_likelihood(z[ok])
        alpha = np.log(model.startprob_ + 1e-300)
        out = np.empty((len(idx), 4))
        for t in range(len(idx)):
            alpha = (logsumexp(alpha[:, None] + logA, axis=0) if t else alpha) + ll[t]
            alpha -= logsumexp(alpha)
            out[t] = alpha
        probs[idx] = np.exp(out)
    return probs


def run_hmm_rf(panel, tr, ca, te, probs, global_p):
    state = np.nanargmax(np.nan_to_num(probs, nan=-1), axis=1)
    cols = ALL_FEATURES
    p = np.full((len(te), H), np.nan)
    for hi, h in enumerate(HORIZONS):
        y = panel[f"y{h}"].to_numpy(float)
        raw_ca, raw_te = np.full(len(ca), np.nan), np.full(len(te), np.nan)
        for k in range(4):
            t_k = tr[(state[tr] == k) & np.isfinite(y[tr]) & R.finite(panel.loc[tr], cols)]
            c_k, e_k = ca[state[ca] == k], te[state[te] == k]
            if len(t_k) < 3000:
                continue
            m = R.factory("random_forest", n_jobs=int(os.environ.get("THREADS", "3"))).fit(
                panel.loc[t_k, cols].to_numpy(np.float32), y[t_k].astype(int))
            for dst, rows_, full in ((raw_ca, c_k, ca), (raw_te, e_k, te)):
                okr = R.finite(panel.loc[rows_], cols)
                pos = np.searchsorted(full, rows_[okr])
                if len(pos):
                    dst[pos] = m.predict_proba(panel.loc[rows_[okr], cols].to_numpy(np.float32))[:, 1]
        yc = y[ca]
        ok = np.isfinite(raw_ca) & np.isfinite(yc)
        if ok.sum() < 500:
            p[:, hi] = global_p[:, hi]
            continue
        ab = R.platt(raw_ca[ok], yc[ok].astype(int))
        p[:, hi] = np.where(np.isfinite(raw_te), R.apply_platt(raw_te, ab), global_p[:, hi])
    return p


def run_moe(panel, tr, ca, te, probs):
    from sklearn.linear_model import LogisticRegression
    p = np.full((len(te), H), np.nan)
    chosen = np.full(len(te), -1)
    sp_ca, sp_te = np.nan_to_num(probs[ca], nan=.25), np.nan_to_num(probs[te], nan=.25)
    for hi, h in enumerate(HORIZONS):
        y = panel[f"y{h}"].to_numpy(float)
        z_ca, z_te = [], []
        for fam in EXPERT_FAMILIES:
            cols = FAMILIES[fam]
            t = tr[np.isfinite(y[tr]) & R.finite(panel.loc[tr], cols)]
            m = R.factory("logistic").fit(panel.loc[t, cols].to_numpy(np.float32), y[t].astype(int))
            z_ca.append(m.decision_function(np.nan_to_num(panel.loc[ca, cols].to_numpy(np.float32))))
            z_te.append(m.decision_function(np.nan_to_num(panel.loc[te, cols].to_numpy(np.float32))))
        z_ca, z_te = np.stack(z_ca, 1), np.stack(z_te, 1)
        design = lambda z, s: np.hstack([z, s, (z[:, :, None] * s[:, None, :]).reshape(len(z), -1)])
        yc = y[ca]
        ok = np.isfinite(yc)
        gate = LogisticRegression(C=1., max_iter=500).fit(design(z_ca[ok], sp_ca[ok]), yc[ok].astype(int))
        p[:, hi] = gate.predict_proba(design(z_te, sp_te))[:, 1]
        if h == 10:  # dominant expert for the 10-minute head: largest |effective weight x logit|
            w = gate.coef_[0]
            n = len(EXPERT_FAMILIES)
            eff = w[:n][None, :] + (sp_te @ w[n + 4:].reshape(n, 4).T)  # design: z (n), s (4), z x s (n x 4)
            chosen = np.argmax(np.abs(eff * z_te), axis=1)
    return p, chosen


# ---------- one fold ----------
def run_fold(panel, starts, start, fold, models, chronos_dir=None, cache=None):
    tr_span, ca_span, te_span = R.windows(start, fold)
    tr = R.rows(panel, tr_span, R.WF["train_every_nth_minute"]).to_numpy()
    ca = R.rows(panel, ca_span).to_numpy()
    te = R.rows(panel, te_span, embargo=False).to_numpy()
    tef = panel.loc[te]
    pflat = np.zeros((len(R.SYMBOLS), H))
    trf = panel.loc[tr]
    for hi, h in enumerate(HORIZONS):
        for si, s in enumerate(R.SYMBOLS):
            sel = trf[trf.symbol == s]
            avail = sel[f"y{h}"].notna() | sel[f"flat{h}"]
            pflat[si, hi] = float(sel.loc[avail, f"flat{h}"].mean()) if avail.any() else 0.
    preds, dists, timing, extra = {}, {}, {}, {}
    for m in models:
        t0 = time.time()
        hit = cache / f"{m}.pkl" if cache else None
        if hit and hit.exists():  # a model finished before a crash or pause is not recomputed
            got = pickle.loads(hit.read_bytes())
            preds.update(got["preds"])
            dists.update(got["dists"])
            extra.update(got["extra"])
            timing[m] = got["timing"]
            continue
        if m == "always_up":
            preds[m] = np.ones((len(te), H))
        elif m == "trend":
            preds[m] = np.repeat((tef["roc15"].to_numpy() > 0).astype(float)[:, None], H, 1)
        elif m in CLASSIC:
            preds[m] = np.stack([R.fit_predict(m, panel, pd.Index(tr), pd.Index(ca), pd.Index(te), h)[0]
                                 for h in HORIZONS], 1)
        elif m in NETS:
            preds[m], dists[m] = run_net(m, panel, starts, tr, ca, te)
        elif m == "p1_chronos":
            if not chronos_dir:
                continue
            raw_ca, raw_te = run_chronos(chronos_dir, panel, starts, [ca[::5], te])
            p = np.full((len(te), H), np.nan)
            for hi, h in enumerate(HORIZONS):
                yc = panel[f"y{h}"].to_numpy(float)[ca[::5]]
                ok = np.isfinite(yc) & np.isfinite(raw_ca[:, hi])
                p[:, hi] = R.apply_platt(raw_te[:, hi], R.platt(raw_ca[ok, hi], yc[ok].astype(int)))
            preds[m] = p
            extra["chronos_raw_test"] = raw_te.astype(np.float32)
        elif m in ("r1_hmm_rf", "m1_moe"):
            if "hmm" not in extra:
                upto = {s: te[panel.symbol.to_numpy()[te] == s].max() + 1 for s in R.SYMBOLS}
                fit_idx = R.rows(panel, tr_span).to_numpy()  # every minute: the HMM needs sequences
                extra["hmm"] = hmm_filter(panel, starts, fit_idx, upto)
            if m == "r1_hmm_rf":
                if "random_forest" not in preds:
                    preds["random_forest"] = np.stack([R.fit_predict("random_forest", panel, pd.Index(tr),
                                                       pd.Index(ca), pd.Index(te), h)[0] for h in HORIZONS], 1)
                preds[m] = run_hmm_rf(panel, tr, ca, te, extra["hmm"], preds["random_forest"])
            else:
                preds[m], extra["moe_chosen"] = run_moe(panel, tr, ca, te, extra["hmm"])
        timing[m] = round(time.time() - t0, 1)
        if hit and m in preds:
            keep = {k: v for k, v in extra.items() if k in ("hmm", "moe_chosen", "chronos_raw_test")}
            hit.write_bytes(pickle.dumps({"preds": {k: v for k, v in preds.items() if k in (m, "random_forest")},
                                          "dists": {k: v for k, v in dists.items() if k == m}, "extra": keep,
                                          "timing": timing[m]}))
    # cubes
    y = [tef[f"y{h}"].to_numpy(float) for h in HORIZONS]
    flat = [tef[f"flat{h}"].to_numpy(bool) for h in HORIZONS]
    roc1 = np.abs(trf["roc1"].to_numpy(float))
    p90 = {s: np.nanquantile(roc1[trf.symbol.to_numpy() == s], .9) for s in R.SYMBOLS}
    event = ((np.abs(tef["roc1"].to_numpy(float)) > tef.symbol.map(p90).to_numpy())
             | (tef["volume_z"].to_numpy(float) > 2))
    ts, c = R.cube(pd.Index(te), panel, {"y": y, "flat": flat, "event": [event] * H,
                                          **{m: [preds[m][:, hi] for hi in range(H)] for m in preds}})
    c["flat"] = np.nan_to_num(c["flat"]).astype(bool)
    c["event"] = np.nan_to_num(c["event"]).astype(bool)
    pf = pflat[None]
    metrics, trades, dist_metrics = {}, {}, {}
    allh = list(range(H))
    for m in preds:
        for hi, h in enumerate(HORIZONS):
            metrics[(m, h)] = R.prob_metrics(preds[m][:, hi], y[hi])
        if m in ("always_up", "trend"):
            continue
        p = c[m]
        trades[(m, "adaptive")] = sim(ts, p, c["y"], c["flat"], pf, allh)
        trades[(m, "adaptive_per_minute")] = sim(ts, p, c["y"], c["flat"], pf, allh, per_minute=True)
        for h in SINGLE_H:
            trades[(m, f"h{h}")] = sim(ts, p, c["y"], c["flat"], pf, [HORIZONS.index(h)])
        trades[(m, "event_adaptive")] = sim(ts, p, c["y"], c["flat"], pf, allh, mask=c["event"])
        trades[(m, "index_rules_adaptive")] = sim(ts, p, c["y"], c["flat"], pf, allh, tie_up=True)
    for m, d in dists.items():
        dm = {}
        for hi, h in enumerate(HORIZONS):
            r = tef[f"ret{h}"].to_numpy(float)
            ok = np.isfinite(r) & np.isfinite(d["q10"][:, hi])
            if not ok.any():
                continue
            strong = (np.abs(r[ok]) > 1.5).astype(float)
            sp = d["strong"][ok, hi]
            dm[h] = {"n": int(ok.sum()), "below_q10": float((r[ok] < d["q10"][ok, hi]).mean()),
                     "below_q90": float((r[ok] < d["q90"][ok, hi]).mean()),
                     "q50_sign_accuracy": float((np.sign(d["q50"][ok, hi]) == np.sign(r[ok])).mean()),
                     "median_width": float(np.median(d["q90"][ok, hi] - d["q10"][ok, hi])),
                     "strong_rate": float(strong.mean()), "strong_brier": float(((sp - strong) ** 2).mean()),
                     "strong_brier_climatology": float(((strong.mean() - strong) ** 2).mean())}
        dist_metrics[m] = dm
    regime = {}
    if "hmm" in extra:
        st = np.nanargmax(np.nan_to_num(extra["hmm"][te], nan=-1), axis=1)
        regime["state_share"] = np.bincount(st, minlength=4).tolist()
        y10 = tef["y10"].to_numpy(float)
        for m in ("random_forest", "r1_hmm_rf", "m1_moe"):
            if m in preds:
                pp = preds[m][:, HORIZONS.index(10)]
                ok = np.isfinite(pp) & np.isfinite(y10)
                regime[m] = [float(((pp[ok & (st == k)] >= .5) == (y10[ok & (st == k)] == 1)).mean())
                             if (ok & (st == k)).any() else None for k in range(4)]
        means = pd.DataFrame(panel.loc[te, HMM_INPUTS].to_numpy(float)).groupby(st).mean()
        regime["state_means"] = {int(k): dict(zip(HMM_INPUTS, map(float, v))) for k, v in means.iterrows()}
        if "moe_chosen" in extra:
            regime["moe_expert_by_state"] = {int(k): np.bincount(extra["moe_chosen"][st == k],
                                                                 minlength=len(EXPERT_FAMILIES)).tolist()
                                             for k in range(4)}
    return {"fold": fold, "test": te_span, "metrics": metrics, "trades": trades, "dist": dist_metrics,
            "regime": regime, "timing": timing, "pflat": pflat.tolist()}


def main(root, out, folds, models=ALL_MODELS, chronos_dir=None):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    panel = load(root)
    starts = symbol_starts(panel)
    start = int(panel.ts.min())
    for fold in folds:
        dst = out / f"fold-{fold}.pkl"
        if dst.exists():
            print("skip", dst, flush=True)
            continue
        t0 = time.time()
        cache = out / f"fold-{fold}-cache"
        cache.mkdir(exist_ok=True)
        res = run_fold(panel, starts, start, fold, models, chronos_dir, cache)
        tmp = dst.with_suffix(".partial")
        tmp.write_bytes(pickle.dumps(res))
        tmp.replace(dst)
        print(f"fold {fold} done in {time.time() - t0:.0f}s", res["timing"], flush=True)


if __name__ == "__main__":
    a, b = sys.argv[3].split("-")
    models = tuple(sys.argv[4].replace("+", ",").split(",")) if len(sys.argv) > 4 and sys.argv[4] else ALL_MODELS
    main(sys.argv[1], sys.argv[2], range(int(a), int(b) + 1), models, sys.argv[5] if len(sys.argv) > 5 else None)
