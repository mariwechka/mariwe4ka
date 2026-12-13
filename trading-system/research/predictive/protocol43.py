"""Stage 43 pre-registration: intelligent entry and profit-to-risk selection for OKX Event Contracts (Up/Down 5/15 min).

Registered before any stage 43 analysis. Separate from ec42-v2, which stays frozen and keeps its own confirmation
(contracts from 16.12.2026, automatic run in the ec42 agent). Stage 43 never reads ec42's confirmation window:
its exploration ends where ec42's confirmation starts and its own confirmation starts three days later.
Changing anything here needs a new VERSION. Research and shadow only: no orders, no keys, no Paper account, Live off.
"""
import hashlib
import json

VERSION = "ec43-v1"

PROTOCOL = {
    "base": "ec42-v2 rules_version, fee scenarios and simulator statuses (imported, not copied)",
    "data": {
        "exploration": "Up/Down contracts expiring before 2026-12-16 00:00 UTC (the same archives as ec42)",
        "exploration_end_ms": 1797379200000,
        "excluded": "2026-12-16 00:00 - 2026-12-19 00:00 UTC: ec42-v2 confirmation, never analysed by stage 43",
        "confirmation_start_ms": 1797638400000,  # 2026-12-19 00:00 UTC
        "confirmation_max_end_ms": 1800316800000,  # 2027-01-19 00:00 UTC: if the minimums are not met, INSUFFICIENT
        "confirmation_min": {"contracts_with_quotes": 1500, "engine_trades_primary": 200},
        "quotes": "ec42-v2 rule: WebSocket book current while its collector session is alive; REST snapshots 5 s",
        "underlying_micro": "micro.sqlite3 per-second spot order book and trades (BTC/ETH/SOL-USDT), receive-time lags",
        "no_lookahead": "every feature at decision time d uses index seconds <= d-1 and books/trades received <= d",
    },
    "checkpoints": {
        "grid_s": 10,  # the engine looks at every contract every 10 s of its life
        "first_s": 10,
        "last": "exp - W - 5 s (never inside the settlement averaging window); OKX's own entry cut-off is UNKNOWN",
        "timing_classes": {"start": [0, .2], "after_first_move": [.2, .4], "middle": [.4, .6], "late": [.6, .8],
                           "near_expiry": [.8, 1.]},  # share of the contract life before the averaging window
        "one_entry_per_contract": True,
    },
    "entry_engine": {
        "probability": "F1 (ec42 Gaussian EWMA) for the side's win probability p",
        "uncertainty": "se = 0.03 (ec42 exploration error bar); p_low = p - 1.645 * se",
        "cost": "all-in cost per share from the book walked for the stake (ask + taker fee), per fee scenario",
        "ev_share": "p * (1 - settlement_fee) - cost",
        "ev_conservative": "p_low * (1 - settlement_fee) - cost",
        "roi": "ev_share / cost (return on the capital put at risk)",
        "max_loss": "the stake (a share that loses pays 0)",
        "profit_to_risk": "(1 - settlement_fee - cost) / cost: payoff of a win per unit lost",
        "ev_per_minute": "roi / minutes until expiry",
        "drawdown_impact": "drawdown of the ledger if this stake is lost, vs the 20 % R1 stop",
        "enter_rule": "ENTER side s only if ev_conservative >= 0.02 in EVERY fee scenario, the side's book fills the "
                      "stake, spread <= 0.20, the stake rule gives >= 1 USDT and no other open position on the symbol; "
                      "the first checkpoint that qualifies is taken; otherwise HOLD with the failed conditions",
        "not_rules": "no price band is pre-selected: cheap shares are not assumed profitable, dear ones not safe",
    },
    "stake_3": {
        "base": "ec42 stake_2: half Kelly on p_low at the worst-scenario all-in cost, R1 caps (10 % stake, 20 % stop), "
                "25 % open exposure, one open position per symbol, <= 50 % of visible depth, cents rounded down",
        "uncertainty": "Kelly fraction multiplied by max(0, 1 - se / 0.10)",
        "drawdown": "multiplied by max(0, 1 - drawdown / 0.20): stakes only shrink after losses (no martingale)",
        "liquidity": "book walked only up to the price where ev_conservative stays >= 0.02",
        "min_stake": 1.0, "below_min": "HOLD, never rounded up", "all_in": "forbidden",
        "milestones_usdt": [20, 30, 40, 50, 60, 70, 80, 90, 100],
        "ledger": "one virtual EC43 ledger of 10 USDT; not an account; existing accounts untouched",
    },
    "hypotheses": {
        "IE1_entry_economic_edge": "the engine's ENTER decisions recorded live by the ec43 shadow agent (confirmation "
                                   "window only): mean net per USDT staked > 0 in all three fee scenarios",
        "FLB1_favourite_longshot": "realised win frequency vs all-in cost of the bought side (1 USDT), every fresh "
                                   "checkpoint, one per contract-side-timing class: logistic slope of y on logit(cost) "
                                   "> 1 (cheap shares overpriced, dear shares underpriced)",
        "RV1_reversal": "logistic model of 'the side currently ahead wins' on logit(F1 of that side) plus oriented "
                        "index features (30 s and 120 s momentum in sd units, 60 s/EWMA volatility ratio, strike "
                        "crossings in 60 s, 120 s range in sd units, distance to the 10 min high and low) has lower log "
                        "loss than logit(F1) alone",
        "MS1_underlying_micro": "same comparison adding oriented spot microstructure of the last 30 s (mean imb5, "
                                "microprice gap, trade imbalance, CVD of 30 s, spread, book updates)",
        "MS2_contract_book": "same comparison adding the contract book (oriented top-5 imbalance, mid - F1, spread, "
                             "book updates in 30 s)",
        "ET1_entry_timing": "descriptive: engine EV and realised net by timing class (no claim)",
        "PB1_price_bands": "descriptive: accuracy, calibration, net, liquidity, frequency and 90 % CI per price band "
                           "0.01-0.10 ... 0.90-0.99 of the bought side (no claim, no band selection)",
    },
    "fitting": {
        "RV1_MS1_MS2": "logistic regression (L2, C=1), standardised features, fit once on all exploration "
                       "checkpoints; coefficients and their hash written to stage43-models.json at the first "
                       "confirmatory run and frozen; exploration reports a chronological 60/40 split with a 1 h purge",
        "rows": "one row per contract and timing class (first fresh checkpoint in the class)",
    },
    "tests": {
        "unit": "contract; bootstrap resamples hours (blocks), 2000 replicates",
        "multiplicity": "Holm over FLB1, RV1, MS1, MS2 (alpha 0.05 one-sided); IE1 is the primary claim and must pass "
                        "in all three fee scenarios at alpha 0.05 each",
        "purge_embargo": "1 h purge between train and test inside exploration; 3-day embargo before confirmation",
    },
    "growth": "10 -> 100 evaluated only by replaying the ec43 ledger's real shadow trades (signal rate, costs, "
              "wins); no Monte Carlo until IE1 passes",
    "admission": "no Paper account and no change to any risk limit from stage 43; a passed IE1 goes to the owner",
    "e3_e4": "protocol40 MICRO_REQUIREMENTS unchanged (14 days, coverage >= 95 %, stale <= 1 %); the pipeline is "
             "prepared and refuses to train before readiness",
}


def digest():
    return hashlib.sha256(json.dumps(PROTOCOL, sort_keys=True).encode()).hexdigest()[:16]
