"""Strategy Research Engine: optimise on development data only, then validate independently.

Protocol (fixed BEFORE any experiment was run; see docs/STRATEGY_RESEARCH_REPORT.md):
  data split per market, chronological:  development 60 % | validation 20 % | holdout 20 %
  1. Optuna TPE searches the parameter space on DEVELOPMENT only. Objective = mean - 0.5*std of the
     Sharpe of three consecutive development segments (rewards consistency); < MIN_DEV_TRADES -> rejected trial.
  2. The single best configuration is evaluated on VALIDATION. Fail -> rejected, holdout never looked at.
  3. Survivors face every independent check on VALIDATION+HOLDOUT (out-of-sample, "OOS"):
     holdout positive, enough trades, bootstrap CI, deflated Sharpe over ALL trials ever run,
     cost/slippage stress, parameter sensitivity, rolling walk-forward re-optimisation, Monte Carlo drawdown,
     regime analysis. Any failure -> rejected with the reason stored.
  Passing makes a strategy a CANDIDATE only. Trading with it needs explicit user approval in the panel.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass

import numpy as np
import optuna
import pandas as pd

from research import stats
from research.fastbt import Costs, Result, daily_returns, metrics, simulate
from research.strategies import COMMON, SPECS, Features, levels, run_spec

log = logging.getLogger("research.engine")
optuna.logging.set_verbosity(optuna.logging.WARNING)

# --- pre-registered acceptance criteria (never loosened to make something pass) ---
MIN_DEV_TRADES = 30
MIN_VAL_TRADES = 30
MIN_OOS_TRADES = 100
MIN_PF = 1.10
MIN_DSR = 0.95
MAX_BOOT_P = 0.05
STRESS_FEE_MULT, STRESS_SLIP_MULT = 1.5, 2.0
MIN_SENSITIVITY_POSITIVE = 0.70
MIN_WF_POSITIVE = 0.60
MAX_MC_DD_P95 = 0.35
MIN_REGIME_TRADES = 20

# per-side spread/slippage assumptions by liquidity tier (bps); fees: OKX regular tier, taker
# NEAR: measured on OKX 2026-12-10 median 3.7 bps, p95 7.4 bps -> modelled at the p95 (was 3 bps, too optimistic)
COST_TIER = {"BTC/USDT": (1.0, 2.0), "ETH/USDT": (1.0, 2.0), "NEAR/USDT": (7.5, 5.0)}
DEFAULT_TIER = (3.0, 5.0)


def costs_for(symbol: str, market: str = "swap") -> Costs:
    spread, slip = COST_TIER.get(symbol, DEFAULT_TIER)
    return Costs(fee=0.0005 if market == "swap" else 0.0010, spread_bps=spread, slippage_bps=slip,
                 funding_8h=0.0001 if market == "swap" else 0.0)


@dataclass
class Split:
    dev: tuple[int, int]
    val: tuple[int, int]
    hold: tuple[int, int]

    @classmethod
    def of(cls, n: int) -> "Split":
        a, b = int(n * 0.6), int(n * 0.8)
        return cls((0, a), (a, b), (b, n))


def window(res: Result, lo: int, hi: int) -> dict:
    """Metrics of a full-series simulation restricted to bars [lo, hi) (trades by entry bar)."""
    tr = res.trades[(res.trades["entry_i"] >= lo) & (res.trades["entry_i"] < hi)]
    sub = Result(res.bar_ret[lo:hi], res.ts[lo:hi], tr.reset_index(drop=True), res.tf)
    m = metrics(sub)
    m["_trade_rets"] = tr["ret"].to_numpy()
    m["_daily"] = daily_returns(sub.bar_ret, sub.ts).to_numpy()
    return m


def clean(m: dict) -> dict:
    return {k: (None if isinstance(v, float) and not math.isfinite(v) else v) for k, v in m.items() if not k.startswith("_")}


def sample(trial: optuna.Trial, space: dict) -> dict:
    p = {}
    for k, spec in space.items():
        if spec[0] == "int":
            p[k] = trial.suggest_int(k, spec[1], spec[2])
        elif spec[0] == "float":
            p[k] = trial.suggest_float(k, spec[1], spec[2])
        else:
            p[k] = trial.suggest_categorical(k, spec[1])
    return p


class Experiment:
    def __init__(self, strategy: str, symbol: str, tf: str, df: pd.DataFrame, market: str = "swap",
                 n_trials: int = 80, seed: int = 0, components: list[tuple[str, dict]] | None = None):
        self.strategy, self.symbol, self.tf, self.market = strategy, symbol, tf, market
        self.F = Features(df, tf)
        self.costs = costs_for(symbol, market)
        self.split = Split.of(len(self.F.df))
        self.n_trials, self.seed = n_trials, seed
        self.components = components  # ensemble members (name, params) fixed on development data
        self.space = {} if components else {**SPECS[strategy].space, **COMMON}
        if market == "spot":
            self.space["side"] = ("cat", ["long"])

    # --- simulation ---------------------------------------------------------------------------
    def run(self, p: dict, costs: Costs | None = None, F: Features | None = None) -> Result:
        F = F or self.F
        if self.components:
            votes = sum(run_spec(SPECS[n], F, {**cp, "side": p["side"]})[0] for n, cp in self.components)
            need = p["min_votes"]
            sig = np.where(votes >= need, 1, np.where(votes <= -need, -1, 0))
            stop, tp = levels(F, p)
            mh = 0
        else:
            sig, stop, tp, mh = run_spec(SPECS[self.strategy], F, p)
        return simulate(F.df, sig, stop, tp, self.tf, costs or self.costs, mh)

    def objective_from(self, res: Result) -> tuple[float, dict]:
        lo, hi = self.split.dev
        m = window(res, lo, hi)
        if m["trades"] < MIN_DEV_TRADES:
            return -10.0 + m["trades"] / MIN_DEV_TRADES, m
        edges = np.linspace(lo, hi, 4).astype(int)
        seg = [window(res, edges[k], edges[k + 1])["sharpe"] for k in range(3)]
        return float(np.mean(seg) - 0.5 * np.std(seg)), m

    def optimise(self, lo_hi: tuple[int, int] | None = None, n_trials: int | None = None, seed: int | None = None):
        """TPE search; when lo_hi is given (walk-forward) the objective uses only that window."""
        trials = []

        def obj(trial):
            p = sample(trial, self.space)
            res = self.run(p)
            if lo_hi is None:
                score, m = self.objective_from(res)
            else:
                m = window(res, *lo_hi)
                score = m["sharpe"] if m["trades"] >= MIN_DEV_TRADES // 2 else -10.0
            trials.append({"number": trial.number, "params": p, "score": score, "dev": clean(m),
                           "sr_daily": float(np.nanmean(m["_daily"]) / np.nanstd(m["_daily"], ddof=1))
                           if len(m["_daily"]) > 10 and np.nanstd(m["_daily"]) > 0 else 0.0})
            return score

        st = optuna.create_study(direction="maximize", sampler=optuna.samplers.TPESampler(seed=self.seed if seed is None else seed))
        st.optimize(obj, n_trials=n_trials or self.n_trials)
        return st.best_params, trials

    # --- independent checks -------------------------------------------------------------------
    def oos(self, res: Result) -> dict:
        return window(res, self.split.val[0], self.split.hold[1])

    def sensitivity(self, p: dict) -> dict:
        """One-at-a-time +-20 % perturbation of every numeric parameter, scored on OOS."""
        rows = []
        for k, spec in self.space.items():
            if spec[0] == "cat":
                continue
            for f in (0.8, 1.2):
                q = dict(p)
                v = p[k] * f
                q[k] = int(round(min(max(v, spec[1]), spec[2]))) if spec[0] == "int" else min(max(v, spec[1]), spec[2])
                if q[k] == p[k]:
                    continue
                m = self.oos(self.run(q))
                rows.append({"param": k, "value": q[k], "oos_return": m["total_return"], "oos_trades": m["trades"]})
        pos = sum(r["oos_return"] > 0 for r in rows)
        return {"variants": rows, "positive_share": pos / len(rows) if rows else 0.0}

    def walk_forward(self, folds: int = 5, trials: int = 30) -> dict:
        """Rolling re-optimisation over the whole history: optimise on window k, trade window k+1."""
        n = len(self.F.df)
        edges = np.linspace(0, n, folds + 2).astype(int)
        out = []
        for k in range(folds):
            tr_lo, tr_hi, te_hi = edges[k], edges[k + 1], edges[k + 2]
            best, _ = self.optimise((tr_lo, tr_hi), n_trials=trials, seed=self.seed + k + 1)
            p = {**best}
            m = window(self.run(p), tr_hi, te_hi)
            out.append({"fold": k, "test_start": int(self.F.df["ts"].iat[tr_hi]), "test_return": m["total_return"],
                        "trades": m["trades"], "sharpe": m["sharpe"]})
        rets = [f["test_return"] for f in out]
        return {"folds": out, "positive_share": float(np.mean([r > 0 for r in rets])),
                "compounded_return": float(np.prod([1 + r for r in rets]) - 1)}

    def regimes(self, res: Result) -> dict:
        reg = self.F.regime().to_numpy()
        tr = res.trades
        dev_lo, dev_hi = self.split.dev
        out = {}
        for r in sorted(set(reg)):
            sel = reg[tr["entry_i"].to_numpy()] == r
            d = tr[sel & (tr["entry_i"] < dev_hi).to_numpy()]["ret"]
            o = tr[sel & (tr["entry_i"] >= self.split.val[0]).to_numpy()]["ret"]
            out[r] = {"dev_trades": int(len(d)), "dev_mean": float(d.mean()) if len(d) else 0.0,
                      "oos_trades": int(len(o)), "oos_mean": float(o.mean()) if len(o) else 0.0}
        allowed = [r for r, v in out.items() if r not in ("anomaly", "illiquid", "unknown")
                   and v["dev_trades"] >= MIN_REGIME_TRADES and v["dev_mean"] > 0
                   and v["oos_trades"] >= MIN_REGIME_TRADES and v["oos_mean"] > 0]
        return {"by_regime": out, "allowed": allowed}

    def crash_days(self, res: Result) -> dict:
        """Historical stress: the strategy on the 5 % worst days of the underlying in the OOS period (reported)."""
        lo, hi = self.split.val[0], self.split.hold[1]
        strat = daily_returns(res.bar_ret[lo:hi], res.ts[lo:hi])
        c = self.F.close.iloc[lo:hi]
        under = c.groupby(pd.to_datetime(self.F.df["ts"].iloc[lo:hi], unit="ms", utc=True).dt.floor("1D").to_numpy()).last().pct_change().dropna()
        worst = under[under <= under.quantile(0.05)].index
        s = strat.reindex(worst).fillna(0)
        return {"days": int(len(worst)), "underlying_mean": float(under.loc[worst].mean()) if len(worst) else 0.0,
                "strategy_mean": float(s.mean()) if len(s) else 0.0, "strategy_worst_day": float(s.min()) if len(s) else 0.0}

    def baseline(self) -> dict:
        c = self.F.close.to_numpy()
        a, b = self.split.val[0], self.split.hold[1] - 1
        return {"buy_and_hold_oos": float(c[b] / c[a] - 1)}

    # --- full protocol ------------------------------------------------------------------------
    def execute(self, total_trials_so_far: int = 0) -> dict:
        t0 = time.time()
        if self.components:
            self.space = {"min_votes": ("int", 1, max(1, len(self.components))), **COMMON}
            if self.market == "spot":
                self.space["side"] = ("cat", ["long"])
        best, trials = self.optimise()
        res = self.run(best)
        dev = window(res, *self.split.dev)
        val = window(res, *self.split.val)
        out = {"strategy": self.strategy, "symbol": self.symbol, "tf": self.tf, "market": self.market,
               "bars": len(self.F.df), "start_ts": int(self.F.df["ts"].iat[0]), "end_ts": int(self.F.df["ts"].iat[-1]),
               "costs": {"per_side": self.costs.per_side(), "funding_8h": self.costs.funding_8h},
               "n_trials": len(trials), "params": best, "trials": trials,
               "dev": clean(dev), "validation": clean(val), "holdout": None, "checks": {}, "reasons": []}
        if self.components:
            out["components"] = self.components
        reasons = out["reasons"]
        if dev["trades"] < MIN_DEV_TRADES:
            reasons.append(f"too few trades on development data ({dev['trades']} < {MIN_DEV_TRADES})")
        if val["trades"] < MIN_VAL_TRADES:
            reasons.append(f"too few validation trades ({val['trades']} < {MIN_VAL_TRADES})")
        if val["total_return"] <= 0:
            reasons.append(f"validation return after costs {val['total_return']:+.2%}")
        if val["profit_factor"] < MIN_PF:
            reasons.append(f"validation profit factor {val['profit_factor']:.2f} < {MIN_PF}")
        if reasons:
            out.update(status="rejected", stage="validation", duration_s=time.time() - t0, loss_analysis=self.loss_analysis(res))
            return out

        hold = window(res, *self.split.hold)
        oos = self.oos(res)
        out["holdout"] = clean(hold)
        out["oos"] = clean(oos)
        chk = out["checks"]
        if hold["total_return"] <= 0:
            reasons.append(f"holdout return after costs {hold['total_return']:+.2%}")
        if hold["profit_factor"] < MIN_PF:
            reasons.append(f"holdout profit factor {hold['profit_factor']:.2f} < {MIN_PF}")
        if oos["trades"] < MIN_OOS_TRADES:
            reasons.append(f"only {oos['trades']} out-of-sample trades (< {MIN_OOS_TRADES})")
        chk["bootstrap"] = stats.bootstrap_mean(oos["_trade_rets"], block=5)
        if not chk["bootstrap"]["lo"] > 0:
            reasons.append(f"bootstrap 95% CI of mean trade includes 0 ({chk['bootstrap']['lo']:+.4%} .. {chk['bootstrap']['hi']:+.4%})")
        sr_var = float(np.var([t["sr_daily"] for t in trials if t["score"] > -10])) if len(trials) > 2 else 0.0
        chk["deflated_sharpe"] = stats.deflated_sharpe(oos["_daily"], total_trials_so_far + len(trials), sr_var)
        if chk["deflated_sharpe"]["dsr"] < MIN_DSR:
            reasons.append(f"deflated Sharpe {chk['deflated_sharpe']['dsr']:.2f} < {MIN_DSR} "
                           f"after {chk['deflated_sharpe']['n_trials']} trials in total")
        stressed = self.oos(self.run(best, self.costs.scaled(STRESS_FEE_MULT, STRESS_SLIP_MULT)))
        chk["cost_stress"] = {"fee_mult": STRESS_FEE_MULT, "slip_mult": STRESS_SLIP_MULT, **clean(stressed)}
        if stressed["total_return"] <= 0:
            reasons.append(f"not robust to costs: OOS {stressed['total_return']:+.2%} with fees x{STRESS_FEE_MULT}, slippage x{STRESS_SLIP_MULT}")
        chk["fee_curve"] = [{"fee_mult": f, "oos_return": self.oos(self.run(best, self.costs.scaled(f, f)))["total_return"]}
                            for f in (0.5, 1.0, 1.5, 2.0, 3.0)]
        chk["sensitivity"] = self.sensitivity(best)
        if chk["sensitivity"]["positive_share"] < MIN_SENSITIVITY_POSITIVE:
            reasons.append(f"fragile parameters: {chk['sensitivity']['positive_share']:.0%} of +-20% variants profitable")
        chk["walk_forward"] = self.walk_forward()
        if chk["walk_forward"]["positive_share"] < MIN_WF_POSITIVE or chk["walk_forward"]["compounded_return"] <= 0:
            reasons.append(f"walk-forward: {chk['walk_forward']['positive_share']:.0%} folds positive, "
                           f"compounded {chk['walk_forward']['compounded_return']:+.2%}")
        chk["monte_carlo"] = stats.monte_carlo(oos["_trade_rets"])
        if chk["monte_carlo"] and chk["monte_carlo"]["dd_p95"] > MAX_MC_DD_P95:
            reasons.append(f"Monte Carlo 95th percentile drawdown {chk['monte_carlo']['dd_p95']:.0%} > {MAX_MC_DD_P95:.0%}")
        chk["crash_days"] = self.crash_days(res)
        chk["regimes"] = self.regimes(res)
        if not chk["regimes"]["allowed"]:
            reasons.append("no market regime with a positive edge on both development and OOS data")
        chk["baseline"] = self.baseline()
        out.update(status="rejected" if reasons else "passed", stage="independent", duration_s=time.time() - t0,
                   loss_analysis=self.loss_analysis(res))
        return out

    def loss_analysis(self, res: Result) -> dict:
        """Why trades lose: by regime, direction, holding time, and how costs compare with the gross edge."""
        tr = res.trades.copy()
        if tr.empty:
            return {}
        reg = self.F.regime().to_numpy()
        tr["regime"] = reg[tr["entry_i"].to_numpy()]
        tr["bars"] = tr["exit_i"] - tr["entry_i"]
        cost_rt = 2 * self.costs.per_side()
        losers = tr[tr["ret"] <= 0]
        by = lambda col: {str(k): {"trades": int(len(g)), "mean": float(g["ret"].mean()), "share_losing": float((g["ret"] <= 0).mean())}
                          for k, g in tr.groupby(col)}
        return {"round_trip_cost": cost_rt, "mean_gross_trade": float(tr["ret"].mean() + cost_rt),
                "cost_share_of_gross_abs": float(cost_rt / max(1e-12, (tr["ret"] + cost_rt).abs().mean())),
                "losers_within_cost": float(((losers["ret"] > -cost_rt * 1.5)).mean()) if len(losers) else 0.0,
                "by_regime": by("regime"), "by_direction": by("dir"),
                "by_holding": by(pd.cut(tr["bars"], [0, 2, 5, 20, 100, 10 ** 9], labels=["1-2", "3-5", "6-20", "21-100", ">100"]))}
