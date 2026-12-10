"""Markdown report of everything the research engine has computed (all results, including failures)."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from sqlalchemy import select

from database.models import ResearchExperiment
from research import engine as E


def _pct(v) -> str:
    return "—" if v is None else f"{v:+.1%}"


def _f(v, d=2) -> str:
    return "—" if v is None else f"{v:.{d}f}"


def reason_kind(r: str) -> str:
    for key, label in [("too few", "too few trades"), ("validation return", "validation loss after costs"),
                       ("validation profit factor", "validation PF < 1.1"), ("holdout return", "holdout loss after costs"),
                       ("holdout profit factor", "holdout PF < 1.1"), ("out-of-sample trades", "< 100 OOS trades"),
                       ("bootstrap", "bootstrap CI includes 0"), ("deflated Sharpe", "deflated Sharpe < 0.95"),
                       ("not robust to costs", "fails cost stress"), ("fragile", "fragile parameters"),
                       ("walk-forward", "walk-forward fails"), ("Monte Carlo", "Monte Carlo drawdown"),
                       ("regime", "no regime with edge"), ("Holm", "not significant after Holm"), ("bars", "not enough data")]:
        if key in r:
            return label
    return r[:40]


def regime_section(root: str, symbols: list[str], tfs: list[str]) -> list[str]:
    from core.types import TF_SECONDS
    from research.data import load
    from research.regime import study
    L = ["", "## Market states: share of time and next-bar return (full history, in-sample description)", "",
         "| market | state | share | next-bar mean (bps) | t-stat | annualised vol |", "|---|---|---|---|---|---|"]
    for s in symbols:
        for tf in tfs:
            df = load(root, s, tf)
            if len(df) < 1000:
                continue
            for k, v in sorted(study(df, TF_SECONDS[tf]).items()):
                if v["share"] >= 0.005:
                    L.append(f"| {s} {tf} | {k} | {v['share']:.0%} | {v['fwd_mean_bps']:+.1f} | {v['fwd_t']:+.1f} | {v['ann_vol']:.0%} |")
    return L


async def build(db, ml: dict | None = None, ob: dict | None = None, root: str | None = None) -> str:
    async with db.session() as s:
        rows = (await s.execute(select(ResearchExperiment).order_by(ResearchExperiment.id))).scalars().all()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    L = [f"# Strategy research results (generated {now})", "",
         f"Experiments: **{len(rows)}**, optimisation trials: **{sum(r.n_trials for r in rows)}**, "
         f"passed every independent check: **{sum(r.status == 'passed' for r in rows)}**.", "",
         "Acceptance criteria (pre-registered, see research/engine.py): validation and holdout each profitable after costs with "
         f"PF ≥ {E.MIN_PF}; ≥ {E.MIN_OOS_TRADES} out-of-sample trades; bootstrap 95% CI of the mean trade > 0; deflated Sharpe ≥ {E.MIN_DSR} "
         f"over all trials ever run; profitable with fees ×{E.STRESS_FEE_MULT} and slippage ×{E.STRESS_SLIP_MULT}; ≥ {E.MIN_SENSITIVITY_POSITIVE:.0%} of ±20% "
         f"parameter variants profitable; ≥ {E.MIN_WF_POSITIVE:.0%} walk-forward folds positive; Monte Carlo 95th pct drawdown ≤ {E.MAX_MC_DD_P95:.0%}; "
         "an edge in at least one market state on development AND out-of-sample data; Holm correction across all independent tests.", ""]

    L += ["## By strategy", "", "| strategy | experiments | reached holdout | passed | median validation return | best validation return | median dev→val Sharpe drop |",
          "|---|---|---|---|---|---|---|"]
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault(r.strategy, []).append(r)
    for name, rs in sorted(by.items()):
        vr = [(r.result.get("validation") or {}).get("total_return") for r in rs]
        vr = [v for v in vr if v is not None]
        drop = [(r.result.get("dev") or {}).get("sharpe", 0) - (r.result.get("validation") or {}).get("sharpe", 0)
                for r in rs if r.result.get("validation")]
        L.append(f"| {name} | {len(rs)} | {sum(r.stage == 'independent' for r in rs)} | {sum(r.status == 'passed' for r in rs)} | "
                 f"{_pct(float(np.median(vr)) if vr else None)} | {_pct(max(vr) if vr else None)} | {_f(float(np.median(drop)) if drop else None)} |")

    L += ["", "## By timeframe", "", "| timeframe | experiments | reached holdout | passed | median validation return |", "|---|---|---|---|---|"]
    for tf in ["1m", "3m", "5m", "15m", "30m", "1h", "4h"]:
        rs = [r for r in rows if r.timeframe == tf]
        if rs:
            vr = [(r.result.get("validation") or {}).get("total_return") for r in rs if r.result.get("validation")]
            L.append(f"| {tf} | {len(rs)} | {sum(r.stage == 'independent' for r in rs)} | {sum(r.status == 'passed' for r in rs)} | "
                     f"{_pct(float(np.median(vr)) if vr else None)} |")

    kinds = Counter(reason_kind(x) for r in rows for x in r.reasons)
    L += ["", "## Why strategies were rejected (count of experiments per failed criterion)", "", "| criterion | experiments |", "|---|---|"]
    L += [f"| {k} | {v} |" for k, v in kinds.most_common()]

    passed = [r for r in rows if r.status == "passed"]
    L += ["", "## Passed every check", ""]
    if not passed:
        L.append("**None.** No configuration showed a statistically robust edge after costs.")
    for r in passed:
        o = r.result.get("oos") or {}
        L.append(f"- #{r.id} {r.strategy} {r.symbol} {r.timeframe}: OOS {_pct(o.get('total_return'))}, PF {_f(o.get('profit_factor'))}, "
                 f"Sharpe {_f(o.get('sharpe'))}, MaxDD {_pct(o.get('max_drawdown'))}, {o.get('trades')} trades, regimes {r.result['checks']['regimes']['allowed']}, approval: {r.approval}")

    ind = sorted([r for r in rows if r.stage == "independent"], key=lambda r: -((r.result.get("oos") or {}).get("total_return") or -9))
    L += ["", f"## Reached the independent stage ({len(ind)} experiments, best 30 by OOS return)", "",
          "| # | strategy | market | tf | dev | validation | holdout | OOS PF | OOS Sharpe | OOS MaxDD | OOS trades | bootstrap CI (mean trade) | DSR | WF folds + | failed |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in ind[:30]:
        res, c = r.result, r.result.get("checks", {})
        o, b = res.get("oos") or {}, c.get("bootstrap") or {}
        L.append(f"| {r.id} | {r.strategy} | {r.symbol} | {r.timeframe} | {_pct(res['dev'].get('total_return'))} | "
                 f"{_pct(res['validation'].get('total_return'))} | {_pct((res.get('holdout') or {}).get('total_return'))} | "
                 f"{_f(o.get('profit_factor'))} | {_f(o.get('sharpe'))} | {_pct(o.get('max_drawdown'))} | {o.get('trades')} | "
                 f"{_pct(b.get('lo'))} … {_pct(b.get('hi'))} | {_f((c.get('deflated_sharpe') or {}).get('dsr'))} | "
                 f"{_pct((c.get('walk_forward') or {}).get('positive_share'))} | {len(r.reasons)} |")

    if root:
        syms = sorted({r.symbol for r in rows})
        L += regime_section(root, syms, ["4h", "1h"])
    agg: dict = {}
    for r in rows:
        for k, v in ((r.result.get("loss_analysis") or {}).get("by_regime") or {}).items():
            a = agg.setdefault(k, [0, 0.0])
            a[0] += v["trades"]
            a[1] += v["trades"] * v["mean"]
    if agg:
        L += ["", "## All optimised strategies' trades by market state at entry (net of costs, whole sample)", "",
              "| state | trades | mean net trade |", "|---|---|---|"]
        L += [f"| {k} | {n} | {(t / n if n else 0):+.3%} |" for k, (n, t) in sorted(agg.items(), key=lambda x: -x[1][0])]

    if ml:
        L += ["", "## Machine-learning study (test period, after costs)", "",
              "| market | model | log-loss | baseline log-loss | ECE | trades | mean net trade | 95% CI | passes |", "|---|---|---|---|---|---|---|---|---|"]
        for m in ml.get("markets", []):
            if "error" in m:
                L.append(f"| {m['symbol']} {m['tf']} | error | {m['error'][:60]} | | | | | | |")
                continue
            for name, v in m["models"].items():
                if "error" in v:
                    L.append(f"| {m['symbol']} {m['tf']} | {name} | error | | | | | | no |")
                    continue
                t = v["trading_test"]
                L.append(f"| {m['symbol']} {m['tf']} | {name} | {v['logloss']:.4f} | {m['baseline']['logloss']:.4f} | {v['ece']:.3f} | "
                         f"{t['trades']} | {t['mean_net']:+.3%} | {_pct(t['ci_lo'])} … {_pct(t['ci_hi'])} | {'yes' if v['passes'] else 'no'} |")
    if ob:
        L += ["", "## Order-book study (forward data collected by the worker)", ""]
        for sym, v in (ob.get("symbols") or {}).items():
            L.append(f"- {sym}: {v.get('samples')} snapshots, median spread {_f(v.get('spread_bps_median'))} bps — {v.get('verdict')}")
        if not ob.get("symbols"):
            L.append("- no snapshots recorded yet")
    return "\n".join(L) + "\n"


async def write(db, root: str) -> Path:
    ml = await db.kv_get("research_ml_study")
    ob = await db.kv_get("research_orderbook_study")
    p = Path(root) / "reports" / "research_latest.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(await build(db, ml, ob, root))
    return p
