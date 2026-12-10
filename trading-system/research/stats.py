"""Statistics for honest strategy evaluation: bootstrap CIs, Monte Carlo, (deflated) Sharpe, Holm correction."""
from __future__ import annotations

import math

import numpy as np
from scipy import stats as sps

EULER = 0.5772156649


def bootstrap_mean(x: np.ndarray, n: int = 5000, alpha: float = 0.05, block: int = 1, seed: int = 0) -> dict:
    """Moving-block bootstrap of the mean trade return. p = share of resamples with mean <= 0 (one-sided)."""
    x = np.asarray(x, float)
    if len(x) < 5:
        return {"mean": float(x.mean()) if len(x) else 0.0, "lo": float("nan"), "hi": float("nan"), "p": 1.0}
    rng = np.random.default_rng(seed)
    b = max(1, min(block, len(x) // 2))
    k = math.ceil(len(x) / b)
    starts = rng.integers(0, len(x) - b + 1, size=(n, k))
    idx = (starts[:, :, None] + np.arange(b)).reshape(n, -1)[:, :len(x)]
    means = x[idx].mean(axis=1)
    return {"mean": float(x.mean()), "lo": float(np.quantile(means, alpha / 2)), "hi": float(np.quantile(means, 1 - alpha / 2)),
            "p": float((means <= 0).mean())}


def max_dd(eq: np.ndarray) -> np.ndarray:
    peak = np.maximum.accumulate(eq, axis=-1)
    return (1 - eq / peak).max(axis=-1)


def monte_carlo(trade_rets: np.ndarray, n: int = 5000, seed: int = 0, fraction: float = 1.0) -> dict:
    """Resample trades with replacement (same count) -> distribution of final equity and drawdown.
    `fraction` scales each trade's P&L (position size as a share of equity)."""
    r = np.asarray(trade_rets, float) * fraction
    if len(r) < 5:
        return {}
    rng = np.random.default_rng(seed)
    sims = r[rng.integers(0, len(r), size=(n, len(r)))]
    eq = np.cumprod(1 + sims, axis=1)
    fin, dd = eq[:, -1] - 1, max_dd(np.concatenate([np.ones((n, 1)), eq], axis=1))
    return {"final_p05": float(np.quantile(fin, 0.05)), "final_median": float(np.median(fin)), "final_p95": float(np.quantile(fin, 0.95)),
            "p_loss": float((fin < 0).mean()), "dd_median": float(np.median(dd)), "dd_p95": float(np.quantile(dd, 0.95)),
            "p_dd_over_50": float((dd > 0.5).mean())}


def sharpe_stats(daily: np.ndarray) -> tuple[float, float, float, int]:
    d = np.asarray(daily, float)
    d = d[~np.isnan(d)]
    if len(d) < 10 or d.std(ddof=1) == 0:
        return 0.0, 0.0, 3.0, len(d)
    return float(d.mean() / d.std(ddof=1)), float(sps.skew(d)), float(sps.kurtosis(d, fisher=False)), len(d)


def psr(sr: float, n: int, skew: float, kurt: float, sr_star: float = 0.0) -> float:
    """Probabilistic Sharpe Ratio (Bailey & Lopez de Prado), per-period (non-annualised) Sharpe."""
    if n < 10:
        return 0.0
    den = math.sqrt(max(1e-12, 1 - skew * sr + (kurt - 1) / 4 * sr * sr))
    return float(sps.norm.cdf((sr - sr_star) * math.sqrt(n - 1) / den))


def expected_max_sr(n_trials: int, sr_var: float) -> float:
    """Expected maximum of n_trials Sharpe estimates under the null (per-period units)."""
    if n_trials < 2 or sr_var <= 0:
        return 0.0
    return math.sqrt(sr_var) * ((1 - EULER) * sps.norm.ppf(1 - 1 / n_trials) + EULER * sps.norm.ppf(1 - 1 / (n_trials * math.e)))


def deflated_sharpe(daily: np.ndarray, n_trials: int, sr_var: float) -> dict:
    sr, sk, ku, n = sharpe_stats(daily)
    star = expected_max_sr(n_trials, sr_var)
    return {"sr_daily": sr, "sr_annual": sr * math.sqrt(365), "sr_threshold_daily": star, "n_trials": n_trials,
            "psr": psr(sr, n, sk, ku, 0.0), "dsr": psr(sr, n, sk, ku, star)}


def holm(pvals: list[float], alpha: float = 0.05) -> list[bool]:
    """Holm-Bonferroni: which hypotheses survive family-wise error control."""
    order = np.argsort(pvals)
    m = len(pvals)
    ok = [False] * m
    for rank, i in enumerate(order):
        if pvals[i] <= alpha / (m - rank):
            ok[i] = True
        else:
            break
    return ok
