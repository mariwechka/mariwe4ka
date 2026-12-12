"""Stage 38 research protocol, registered before any model result was seen. Change only by a new VERSION."""
import hashlib
import json

VERSION = "predictive-v1"
PROTOCOL = {
    "version": VERSION,
    "data": {
        "settlement_venue": "OKX spot 1m candles (BTC-USDT, ETH-USDT, SOL-USDT); entry = open of the next minute, "
                            "exit = open h minutes later (bar proxy of the tick rules)",
        "feature_only_venue": "Binance spot 1m klines (taker-buy volume, trades, price lead)",
        "days": 180, "development_days": 150, "holdout_days": 30,
        "order_book": "not available historically; collected live by the shadow service only",
    },
    "horizons": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 15],
    "target": "UP vs DOWN of the settlement price; FLAT excluded from fitting, its rate estimated per symbol and "
              "horizon on the training window",
    "walk_forward": {"train_days": 60, "calibration_days": 10, "test_days": 10, "step_days": 10,
                     "folds": 8, "embargo_minutes": 30, "train_every_nth_minute": 5,
                     "note": "tests cover development days 70-150; the holdout (days 150-180) is scored once"},
    "models": {
        "logistic": "StandardScaler + LogisticRegression(C=0.1)",
        "random_forest": "RandomForest(200 trees, max_depth 6, min_samples_leaf 200)",
        "lightgbm": "LGBM(300 trees, lr 0.03, 15 leaves, min_child_samples 200, subsample 0.8, colsample 0.8)",
        "xgboost": "XGB(300 trees, depth 4, lr 0.03, min_child_weight 50, subsample 0.8, colsample 0.8)",
        "catboost": "CatBoost(300 iterations, depth 4, lr 0.05)",
        "ar_logit": "time-series model: logistic regression on the last 15 one-minute log returns",
        "ensemble": "mean of calibrated logistic, lightgbm, xgboost, catboost",
    },
    "baselines": ["random (seed 38)", "always_up", "always_down", "trend (sign roc15)", "reversion (-sign sma_gap_20)",
                  "live laboratory accounts A/B/C and the order-book account (forward results, not replayable)"],
    "calibration": "Platt scaling on the calibration window (logistic on logit of the raw probability)",
    "decision": {"payout": .85, "ev": "0.85 * p_win - p_loss, with p_win, p_loss scaled by (1 - p_flat)",
                 "ev_threshold": .02, "account": "one open contract at a time, 10 USDT, stake 0.10",
                 "policies": ["adaptive (best EV over symbols and horizons)", "fixed horizon h (best EV over symbols)"]},
    "metrics": ["trades", "accuracy among decisive", "net units per stake", "net per trade", "profit factor",
                "max drawdown of a 10 USDT account", "Brier vs climatology", "log loss", "calibration error"],
    "statistics": {"bootstrap": "20000 resamples of whole UTC days", "lower_bound": "one-sided 95%",
                   "multiple_testing": "Holm over every holdout candidate"},
    "screening": "a model/policy goes to the holdout only if on development tests: trades >= 300, net per trade > 0 "
                 "and the unadjusted one-sided 95% day-bootstrap lower bound > 0; at most 5 candidates",
    "promotion": "holdout: trades >= 150, Holm-adjusted lower bound of net per trade > 0, Brier below climatology, "
                 "drawdown <= 20%, positive net on at least 2 of 3 symbols. Only then a new Paper account is opened.",
    "ablation": "lightgbm and logistic refit without each feature family on development folds",
    "conflicts": {"definitions": {"chart_vs_flow": "sign(roc5) != sign(delta5)",
                                  "trend_vs_fading_momentum": "ema_gap_9_21 and roc5 agree, momentum_fade < 0",
                                  "into_level": "UP with dist_high_atr < 0.5 or DOWN with dist_low_atr < 0.5",
                                  "weak_breakout": "breakout != 0 with volume_ratio < 0",
                                  "short_vs_long": "sign(roc5) != sign(roc60)"},
                  "resolutions": ["model decides (features included)", "skip when the conflict is present"]},
    "payout_scenarios": [.70, .75, .80, .85, .90, .95],
    "monte_carlo": "20000 paths, win rate drawn from its Beta posterior, observed VOID and FLAT rates, "
                   "day-level correlation by resampling whole days of outcomes; stop at <= 8 USDT, "
                   "drawdown >= 20% or 100 USDT",
}


# Registered 12.12.2026 after the holdout and before any shadow contract existed. Kept outside PROTOCOL so the
# digest of the pre-registered research stays unchanged.
FORWARD = {
    "candidate": "random_forest, fixed 6-minute expiry (best holdout result, Holm lower bound -0.0001: not promoted)",
    "evidence": "shadow contracts entered and settled on real OKX trades by the laboratory tick rules",
    "paper_gate": "at least 300 decisive shadow contracts and a one-sided 95% binomial lower bound of accuracy above "
                  "54.05% (break-even at 85%) and positive net result; a Paper account is then opened by a person, "
                  "never by the service",
    "stop_shadow": "after 300 decisive contracts with accuracy below 54.05%, the candidate is rejected",
}


def digest():
    return hashlib.sha256(json.dumps(PROTOCOL, sort_keys=True).encode()).hexdigest()[:16]
