"""Stage 41 protocol, registered 12.12.2026 before any stage 41 model, VOID or sensitivity result was computed.
Change only by a new VERSION. Frozen stage 38-40 candidates (RF, E2, E2+H5, E2+H6) are not touched."""
import hashlib
import json

VERSION = "ai41-v1"

PROTOCOL = {
    "version": VERSION,
    "data": {
        "development": "stage 38 panel (OKX 1m + Binance 1m, 15.06-12.12.2026, 180 days). Already used by stages 38-40, "
                       "so it is development only: walk-forward folds 0-10 (tests on days 70-180).",
        "replication": "untouched period 17.01-16.06.2026 (150 days immediately before the stage 38 window), "
                       "acquired once by the same code, never used before. Frozen recipes are re-run walk-forward "
                       "inside it (folds 0-7, tests on its days 70-150) exactly once.",
        "forward": "new shadow observations after deployment (the only data that is after every decision)",
        "limitation": "the replication period is earlier in calendar time than development; it is independent "
                      "(never seen) but not later. The forward shadow remains the decisive evidence.",
    },
    "walk_forward": {"train_days": 60, "calibration_days": 10, "test_days": 10, "step_days": 10,
                     "embargo_minutes": 30, "purge": "train/cal rows whose label reaches past the window end are "
                     "dropped (embargo 30 min >= longest horizon 15 min)", "train_every_nth_minute": 5},
    "candidates": {
        "baselines": ["always_up", "trend (sign roc15)", "logistic (stage 38 recipe)", "random_forest (stage 38)",
                      "catboost (stage 38 recipe)", "E2 meta (frozen, scored on development only)"],
        "N1_gru_multi": "GRU(64 units, 1 layer) on the last 60 minutes x 9 per-minute channels plus the 49 stage 38 "
                        "features of the decision minute; joint heads for all 11 horizons: P(UP), return quantiles "
                        "q10/q50/q90, P(|return| > 1.5 ATR). Adam lr 1e-3, batch 512, <= 8 epochs, early stop on "
                        "calibration-window loss, seed 41.",
        "N2_gru_single": "same as N1 but one network per horizon for 6, 10 and 15 minutes (joint vs separate ablation)",
        "N3_tcn_multi": "temporal convolutional network (4 dilated causal conv blocks, 32 channels, dilations "
                        "1/2/4/8) with the N1 inputs and heads",
        "P1_chronos": "Chronos-Bolt-small (Apache-2.0, 48M parameters) zero-shot on the last 512 log closes; P(UP) at "
                      "h = CDF at 0 interpolated from its 9 quantiles; then the same Platt calibration. Pretraining "
                      "corpus is not published in full: its result can never be final evidence.",
        "R1_hmm_regime": "Gaussian HMM, 4 states, on causal inputs (roc15, rv15, volume_z, adx) fitted on the train "
                         "window; state probabilities by the forward filter only (no smoothing); one RF per state "
                         "vs the global RF",
        "M1_moe": "experts = logistic models on single feature families (trend, momentum, volatility, flow, "
                  "structure, cross); gate = logistic regression on calibration-window expert logits interacted "
                  "with R1 filtered state probabilities; HOLD unless EV > threshold",
        "event_policy": "for the best screened model: decide only on event minutes (|roc1| > train p90 or "
                        "volume_z > 2), compared with the every-minute policy",
    },
    "rejected_before_training": {
        "transformer_patchtst": "about 260k minutes per symbol with a very low signal-to-noise ratio and CPU only; "
                                "a compact recurrent and a convolutional network cover the sequence hypothesis",
        "nbeats_nhits": "point-forecast architectures for smooth series; direction probability would come from a "
                        "point estimate",
        "timesfm_2_5": "200M parameters, about 4x Chronos-Bolt-small on CPU, pretraining corpus not published in "
                       "full; Chronos covers the pretrained-model hypothesis",
        "unlimited_search": "no hyperparameter search: one configuration per architecture",
    },
    "distribution": {"outputs": ["P(UP)", "P(DOWN)", "P(FLAT) (training-window rate)", "expected return (q50)",
                                 "q10-q90 range", "uncertainty = q90 - q10", "P(strong move)",
                                 "P(reversal) = P(direction opposite to roc15)"],
                     "checks": ["Brier and log loss vs climatology", "reliability in 10 bins",
                                "quantile coverage of q10 and q90", "Brier of P(strong move)"]},
    "multi_horizon": "joint (N1) vs separate (N2) on 6/10/15 min; expiry chosen by max EV per minute of contract "
                     "(EV / h) among horizons, never by outcome",
    "decision": {"payout": .85, "ev_threshold": .02, "one_open_contract": True,
                 "policies": ["adaptive (best EV)", "adaptive_per_minute (best EV/h)", "fixed 6", "fixed 10",
                              "fixed 15"]},
    "screening_on_development": "a new model/policy is nominated only if: trades >= 300, net per trade above the "
                                "RF of the same policy, Brier below climatology, Holm-adjusted (over every "
                                "stage 41 candidate x policy) one-sided 95% day-block bootstrap lower bound > 0",
    "replication_success": "trades >= 150, Holm-adjusted lower bound > 0 over nominated candidates, Brier below "
                           "climatology, positive on >= 2 of 3 symbols. Success makes a model eligible for a "
                           "shadow track, never for Paper.",
    "statistics": {"bootstrap": "20000 resamples of whole UTC days", "lower_bound": "one-sided 95%",
                   "multiple_testing": "Holm", "seed": 41},
    "ablation": "N1 without the sequence branch (tabular only), without the flow channels, without peers",
    "execution": {
        "data": "laboratory bets with their scans (trades_15s and the stored scan data), chronological halves",
        "models": ["constant", "stage 40 EQP (frozen recalibration)", "X1 logistic", "X2 gradient boosting "
                   "(LightGBM, 200 trees, 15 leaves)"],
        "features": ["trade rate 15 s and 60 s", "inter-trade gap (where stored)", "spread", "symbol", "hour", "weekday",
                     "volatility", "contract minutes"],
        "metrics": ["Brier", "log loss", "reliability", "false-rejection rate at P < 0.5 and 0.6",
                    "net per decision-hour of the bets kept"],
        "joint": "test independence of win (given executed) and P(execute) by logistic regression of win on "
                 "logit P(execute) with symbol/hour controls; joint EV = P(exec) * (payout * p - (1 - p))",
    },
    "void_audit": {
        "reasons": ["no entry trade", "no settlement trade", "stale quotes", "websocket gap", "clock",
                    "restart", "liquidity", "other"],
        "trade_check": "for recent VOID bets, OKX REST /market/history-trades (all fills) is queried for the "
                       "entry and settlement windows: a fill there that the laboratory did not see is a data loss; "
                       "no fill is a property of the tick rules",
        "stale_rows": "cause of the 1.3% stale order-book rows by symbol, hour and gap length; nothing deleted",
    },
    "fixed_time_rules": {
        "source": "official OKX help pages on Event Contracts (Up/Down 5 and 15 minutes, BTC/ETH/SOL index, "
                  "settlement = mean of per-second index over 30 s / 60 s before expiry, tie resolves Up, price "
                  "0.01-0.99 per 1 USDT share)",
        "simulator": "separate offline simulator only: index-like settlement (no VOID for missing trades, tie = Up) "
                     "on the bar proxy; the live laboratory rules are not changed",
    },
    "sensitivity": {"accuracy": [.50, .525, .55, .575, .60, .625, .65, .675, .70, .725, .75, .775, .80, .85],
                    "void": [0, .2, .4, .6, .8], "payout": [.70, .80, .85, .90, .95],
                    "signals_per_hour": [.75, 2, 4, 8], "expiry_min": [5, 15],
                    "policies": [["kelly_05", "R3"], ["risk_constrained_kelly", "R2"]],
                    "paths": 4000, "horizon_h": 48, "min_stake": 1.0,
                    "note": "hypothetical parameters; the feasible region is not a property of the bot"},
    "resources": "every heavy job through deployment/research-job.ps1, <= 6 CPU, sequential, never with tests",
}


def digest():
    return hashlib.sha256(json.dumps(PROTOCOL, sort_keys=True).encode()).hexdigest()[:16]
