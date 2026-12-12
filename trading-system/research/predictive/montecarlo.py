"""Monte Carlo of the 10 -> 100 USDT goal under the account rules, as registered in the protocol."""
import numpy as np

START, STAKE, FLOOR, DRAWDOWN, GOAL = 10., .10, 8., .20, 100.


def simulate(results, days, payout=.85, paths=20000, horizon_days=365, seed=38):
    """results: per-trade per-stake results (+payout, -1, 0, NaN for VOID); days: UTC day index of each trade."""
    results, days = np.asarray(results, float), np.asarray(days)
    rng = np.random.default_rng(seed)
    uniq = np.unique(days)
    by_day = [results[days == d] for d in uniq]
    decisive = results[np.isfinite(results) & (results != 0)]
    wins, losses = int((decisive > 0).sum()), int((decisive < 0).sum())
    p_hat = wins / max(wins + losses, 1)
    outcomes = {"reached_goal": 0, "stopped_floor": 0, "stopped_drawdown": 0, "running": 0}
    final, goal_days, equity_at = [], [], {30: [], 90: [], 365: []}
    for _ in range(paths):
        p = rng.beta(wins + 1, losses + 1)
        flip_up = max(p - p_hat, 0) / max(1 - p_hat, 1e-9)
        flip_down = max(p_hat - p, 0) / max(p_hat, 1e-9)
        equity = peak = START
        end = "running"
        for day in range(horizon_days):
            for r in by_day[rng.integers(len(by_day))]:
                if not np.isfinite(r) or r == 0:
                    continue  # VOID and FLAT return the stake
                win = r > 0
                if win and rng.random() < flip_down:
                    win = False
                elif not win and rng.random() < flip_up:
                    win = True
                equity += STAKE * (payout if win else -1)
                peak = max(peak, equity)
                if equity >= GOAL:
                    end = "reached_goal"
                elif equity <= FLOOR:
                    end = "stopped_floor"
                elif equity <= peak * (1 - DRAWDOWN):
                    end = "stopped_drawdown"
                if end != "running":
                    break
            for d in equity_at:
                if day + 1 == d:
                    equity_at[d].append(equity)
            if end != "running":
                if end == "reached_goal":
                    goal_days.append(day + 1)
                for d in equity_at:
                    if day + 1 < d:
                        equity_at[d].append(equity)
                break
        outcomes[end] += 1
        final.append(equity)
    q = lambda xs: {k: float(np.quantile(xs, v)) for k, v in (("p05", .05), ("median", .5), ("p95", .95))} if xs else None
    return {"paths": paths, "horizon_days": horizon_days, "payout": payout, "trades_per_day": float(len(results) / max(len(uniq), 1)),
            "observed_wins": wins, "observed_losses": losses,
            "probabilities": {k: v / paths for k, v in outcomes.items()},
            "final_equity": q(final), "equity_after_days": {str(d): q(v) for d, v in equity_at.items()},
            "days_to_goal": q(goal_days)}
