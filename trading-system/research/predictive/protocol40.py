"""Stage 40 protocol, registered 12.12.2026 before any stage 40 analysis ran. Change only by a new VERSION.

growth-v1 (protocol39) stays in force: E2 is frozen (model_meta.json, threshold 0.5505, horizons 10 and 15) and its
forward gate is unchanged. This protocol adds a limited set of filter hypotheses, the accuracy-tier study,
the execution-quality predictor, instrument screening rules, E3/E4 data requirements and the growth re-study.
"""
import hashlib
import json

from research.predictive.protocol39 import NEW_DATA_FROM_MS, digest as digest39

VERSION = "intel-v1"

# Every hypothesis is a rule fixed here; quantile thresholds are taken from the training folds only (folds <= k-1)
# and applied to test fold k = 4..7 of the stage 38 development panel. Nothing is tuned after the first run.
HYPOTHESES = {
    "H1_false_breakout": "skip when false_breakout != 0 (the last bar broke the 30-minute range and closed back inside)",
    "H2_unstable_regime": "skip when rv15 / rv60 is above its 90th training percentile",
    "H3_exhaustion_against": "skip when the last >= 5 bars closed in the trade direction (exhaustion run, late entry)",
    "H4_reversal_against": "skip when divergence (RSI against roc15) points against the trade direction",
    "H5_abnormal_volatility": "skip when atr_rel is above its 95th or below its 5th training percentile",
    "H6_liquidity_drop": "skip when volume_ratio is below its 10th training percentile",
    "H7_cross_market_conflict": "skip when peer_roc5 has the opposite sign of the trade direction",
    "H8_flow_conflict": "skip when delta5 (aggressive buy minus sell) has the opposite sign of the trade direction",
    "H9_multi_timeframe": "trade only when at least 8 of the 11 RF horizons point the same way as the traded one",
}
# Chart versus order book conflict needs order-book history and moves to E3/E4 (MICRO_REQUIREMENTS).

SCREEN = {
    "base": "E2 (RF + meta filter) per expiry 6, 10, 15 on test folds 4-7, the same trade simulator as stage 39",
    "pass": "net per trade above E2 alone on the same rows, trades >= 50 % of E2's, one-sided 95 % day-bootstrap "
            "lower bound > 0 with Holm over 27 tests (9 hypotheses x 3 expiries)",
    "meaning": "a pass only nominates a filter for a later shadow forward test; it never changes the frozen E2",
}

ACCURACY_TIERS = {
    "targets": [.65, .70, .75, .80],
    "method": "rank test-fold E2 trades by meta P(right); thresholds 0.55, 0.575, 0.60, 0.625, 0.65, 0.675, 0.70, "
              "0.75 fixed here; report per threshold trades, trades per day, accuracy with Wilson 95 % interval, "
              "net per trade at 85 % payout; a tier counts as reached only if its Wilson lower bound is above the "
              "target and it keeps at least 100 trades",
}

EXECUTION = {
    "predictor": "P(valid) = P(entry tick in [decision + 100 ms, decision + 1800 ms]) x P(settlement tick in "
                 "[expiry, expiry + 2 s]); each factor 1 - exp(-rate x window) with rate = trades per second of "
                 "that symbol over the previous 60 s; then one logistic recalibration fitted on the earlier half of "
                 "the laboratory bets and tested on the later half",
    "use": "reported with every shadow decision; never gates the frozen tracks; a gate is a new hypothesis",
    "windows": "entry and settlement windows are never widened; missing trades are never replaced by prices",
}

INSTRUMENTS = {
    "universe": "OKX spot USDT pairs, top 25 by 24 h quote volume",
    "measures": "trades per second, share of 1.8 s windows with a trade, spread in bp, depth of 5 levels in USDT",
    "candidate": "share of 1.8 s windows with a trade >= that of BTC-USDT at the same time and spread <= 2 bp",
    "rule": "a candidate only enters an isolated collection; no model from BTC, ETH or SOL is used on it without "
            "its own walk-forward and holdout",
}

MICRO_REQUIREMENTS = {
    "days": 14,
    "coverage": "per symbol >= 95 % of seconds with a book row and <= 1 % rows from stale books",
    "reconnects": "no gap longer than 60 s on more than 3 days",
    "features": ["obi1", "obi5", "microprice_gap", "trade_imbalance", "order_flow", "spread", "depth_change",
                 "aggressive_buy", "aggressive_sell", "bid_change", "ask_change", "price_velocity", "realized_vol"],
    "E3": "RF with stage 38 features plus minute aggregates of these, same walk-forward and holdout rules",
    "E4": "E3 first stage plus the E2-style meta filter trained on its out-of-fold predictions",
}

GROWTH = {
    "horizons_hours": [24, 48, 72, 168, 336, 720],
    "scenarios": {
        "RF": "empirical Beta(808, 624), 2.06 signals per hour, 6-minute expiry",
        "E2_conditional": "historical E2 accuracy as a condition only: Beta(436, 277) from 711 development-fold "
                          "trades (61.2 % of 403, 61.0 % of 308), 0.75 signals per hour, 15-minute expiry",
    },
    "policies": ["fixed_1", "proportional_10", "signal_scaled", "kelly_05", "kelly_1", "kelly_conservative",
                 "risk_constrained_kelly"],
    "risks": ["R2", "R3"],
    "sensitivity": {"payout": [.75, .80, .85, .90], "void_rate": [.205, .35, .50], "rate_factor": [.5, 1, 2],
                    "accuracy": [.54, .564, .59, .61], "latency_seconds": [0, 4, 10]},
    "latency_model": "accuracy shrinks towards 0.5 by the stage 39 direction-agreement factor at that delay",
    "paths": 100_000,
}

ADMISSION = {
    "unchanged": "growth-v1: >= 300 decisive shadow contracts after NEW_DATA_FROM_MS, one-sided 95 % bound above "
                 "54.05 %, net positive, owner confirmation",
    "extra_checks": ["max drawdown of the 1 USDT shadow ledger below 35 %",
                     "dependence: accuracy bound recomputed with day blocks",
                     "execution: VOID share and skipped entries reported per symbol",
                     "stability: no symbol with a one-sided 95 % upper bound below 50 %"],
    "note": "300 contracts are necessary, not sufficient; nothing is relaxed after results are seen",
}

PROTOCOL = {"version": VERSION, "inherits": digest39(), "new_data_from_ms": NEW_DATA_FROM_MS,
            "hypotheses": HYPOTHESES, "screen": SCREEN, "accuracy_tiers": ACCURACY_TIERS, "execution": EXECUTION,
            "instruments": INSTRUMENTS, "micro": MICRO_REQUIREMENTS, "growth": GROWTH, "admission": ADMISSION}


def digest():
    return hashlib.sha256(json.dumps(PROTOCOL, sort_keys=True).encode()).hexdigest()[:16]
