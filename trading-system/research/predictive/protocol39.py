"""Stage 39 protocol, registered 12.12.2026 before any stage 39 experiment ran. Change only by a new VERSION."""
import hashlib
import json

VERSION = "growth-v1"
NEW_DATA_FROM_MS = 1_797_033_600_000  # 2026-12-11 00:00 UTC: everything after stage 38 data; the stage 38 holdout is never reused

PROTOCOL = {
    "version": VERSION,
    "control": "stage 38 random forest, 6-minute expiry, frozen (research/predictive/model.json); forward gate "
               "protocol.FORWARD unchanged",
    "experiments": {
        "E1_control": "frozen RF 6 min, shadow contracts on real OKX trades",
        "E2_meta_label": "second model (LightGBM, 200 trees, depth 4, min_child_samples 500) predicts whether the "
                         "first-stage RF direction is right; inputs: RF calibrated probability, horizon, all stage 38 "
                         "features; trained only on out-of-fold RF predictions of earlier walk-forward folds; "
                         "a signal needs RF EV > 0.02 and meta P(right) >= 0.5505; evaluated on stage 38 "
                         "development folds 4-7 (days 110-150) against RF alone on the same rows",
        "E3_rf_micro": "RF with order-book and trade-flow features from micro.sqlite3; starts only after 14 days "
                       "of collected microstructure",
        "E4_lgbm_micro": "LightGBM with the same inputs as E3; same start condition",
        "E5_adaptive_shadow": "RF for all 11 expiries chooses the expiry with the best EV; shadow only",
    },
    "e2_screen": "net per trade > RF alone on the same folds and one-sided 95% day-bootstrap lower bound > 0 with "
                 "Holm over the 12 policies (11 expiries + adaptive); a pass only nominates E2 for a forward test "
                 "on data after NEW_DATA_FROM_MS (at least 14 days, Holm-adjusted lower bound > 0)",
    "stake_policies": {
        "fixed_1": "1 USDT",
        "proportional": "r x capital, r in {0.05, 0.10, 0.20}",
        "signal_scaled": "0.20 x capital x clip((p - p_be) / 0.05, 0, 1)",
        "ev_scaled": "capital x clip(2 x EV, 0, 0.20)",
        "kelly": "lambda x Kelly fraction, lambda in {0.25, 0.5, 1.0}",
        "kelly_conservative": "0.5 x Kelly fraction at the one-sided 95% lower bound of p",
        "risk_constrained_kelly": "min(Kelly, max_stake) and the stake never exceeds capital - drawdown floor",
        "drawdown_limited": "0.5 x Kelly x (1 - drawdown / dd_stop)",
        "profit_protect": "0.5 x Kelly on capital above a floor that locks half of the profit above 10 USDT",
    },
    "stake_rules": ["minimum executable stake 1 USDT: a smaller proposal is HOLD, never rounded up",
                    "stake rounded down to 0.01 USDT", "no stake if p or its lower bound is unknown",
                    "no stake larger than the risk level's max_stake share of capital (no all-in)",
                    "the stake never depends on the previous result (no martingale)",
                    "one open contract at a time", "no deposits"],
    "risk_levels": {"R1": {"max_stake": .10, "dd_stop": .20}, "R2": {"max_stake": .20, "dd_stop": .35},
                    "R3": {"max_stake": .25, "dd_stop": .50}},
    "milestones": [20, 30, 40, 50, 60, 70, 80, 90, 100],
    "milestone_checks": "at each milestone: last 50 settled contracts accuracy >= break-even - 2 standard errors, "
                        "drawdown below dd_stop/2, model not degraded; otherwise new contracts pause",
    "monte_carlo": {
        "paths": 100_000, "horizons_hours": [1, 3, 6, 12, 24, 48, 168, 720],
        "accuracy": [.50, .54, .564, .60, .65, .70, .75, "empirical Beta(808, 624) from the stage 38 holdout"],
        "signals_per_hour": [2.06, 6.0, 10.0], "expiry_minutes": [6],
        "payouts": [.70, .75, .80, .85, .90, .95], "void_rate": .205, "flat_rate": .005,
        "regime_correlation": "accuracy of each 6-hour block drawn as N(p, 0.03)",
        "per_signal_probability": "model probability = block accuracy + N(0, 0.02), outcome drawn with it",
        "lost_most": "capital <= 5 USDT", "cannot_stake": "capital x max_stake < 1 USDT",
    },
    "pareto": "objectives: P(100 within 48 h) up, P(capital <= 5) down, median drawdown down; a configuration is "
              "reported optimal only if it is on the frontier and P(capital <= 5) <= 5%",
    "admission_dynamic_stakes": "a stake policy may move from shadow to a Paper account only if (1) the model passed "
                                "protocol.FORWARD, (2) Monte Carlo with the shadow posterior gives P(capital <= 5 "
                                "within 48 h) <= 5% and P(risk stop) <= 20%, (3) its shadow ledger has >= 100 settled "
                                "staked contracts, positive net and drawdown <= dd_stop, and (4) the owner confirms",
    "latency": "delays 1, 2, 4, 7, 10 s are measured on micro.sqlite3 trades once 7 days are collected",
}


def digest():
    return hashlib.sha256(json.dumps(PROTOCOL, sort_keys=True).encode()).hexdigest()[:16]
