"""Stage 42 pre-registration: market inefficiency and probability intelligence for OKX Event Contracts (Up/Down 5/15 min).

Registered before any stage 42 analysis of contract quotes or outcomes. Changing anything here needs a new VERSION.
Everything is research or shadow: no orders, no keys, no Paper account, Live stays off.
"""
import hashlib
import json

VERSION = "ec42-v2"

PROTOCOL = {
    "rules_version": {
        "id": "okx-updown-2026-08-17",
        "strike": "OKX index close of the first second of the window (verified 12.12.2026)",
        "settlement": "mean of per-second index closes over the last 30 s (5 min) or 60 s (15 min) before expiry",
        "tie": "settlement >= strike resolves Up",
        "book": "one unified order book per contract quoting the Up share; Down price = 1 - Up price (OKX FAQ)",
    },
    "fees": {  # stage 41 derivation is provisional: three cost scenarios, decisions use the primary one
        "primary": {"taker_k1": .045, "settlement_fee": 0.0, "source": "fee notice 29.04.2026 (settlement fee waived)"},
        "settlement_2pct": {"taker_k1": .045, "settlement_fee": .02, "source": "FAQ wording 'minus a settlement fee'"},
        "taker_double": {"taker_k1": .09, "settlement_fee": 0.0, "source": "stress: formula misread by a factor 2"},
        "rule": "an economic claim must hold in all three scenarios",
    },
    "data": {
        "outcomes": "markets archive (ec41), every settled Up/Down contract since 09.11.2026",
        "index": "OKX 1 s index candles (history-index-candles bar=1s), causal: second s is known at s+1",
        "quotes": "books from the ec41 REST collector (5 s) and the ec42 WebSocket collector (books5, bbo-tbt, trades, "
                  "index-tickers with receive time); a quote is usable at decision time d only if recv_ms <= d and "
                  "d - recv_ms <= 5000, otherwise DATA_UNAVAILABLE",
        "ws_quote_rule": "amendment v2 (13.12.2026, before any confirmation data): books5 pushes only on change, so a "
                         "WebSocket book received at r is current at d if r <= d and one collector session covers both "
                         "(session connect <= r and session alive at >= d - 5000); REST snapshots keep the 5 s rule",
        "index_only_split": {"exploration_end_ms": 1796515200000,   # 2026-12-06 00:00 UTC: fit vol/df parameters
                             "confirmation": [1796515200000, 1797120000000]},  # 06.12-13.12 00:00 UTC, scored once
        "quote_split": {"exploration": "every contract expiring before 2026-12-16 00:00 UTC",
                        "exploration_end_ms": 1797379200000,
                        "confirmation_start_ms": 1797379200000,
                        "confirmation_min_contracts": {"5MIN": 1500, "15MIN": 600},
                        "confirmation_min_quote_coverage": .95,
                        "rule": "confirmatory tests run once, automatically, when both minimums are met; until then "
                                "the status is COLLECTING and no confirmatory number is published"},
    },
    "decision_points": {  # seconds after the window start; Up/Down decided once per contract and offset
        "5MIN": [10, 60, 150, 240],
        "15MIN": [10, 180, 450, 720],
        "last_allowed_s_before_expiry": 30,  # no decision inside the settlement averaging window
    },
    "probability_models": {
        "M0_market": "mid of the best Up bid/ask at decision time; also ask-implied (buy) prices",
        "F1_gauss_ewma": "log index random walk, EWMA variance of 1 s returns (lambda 0.97 per second-bar, 15 min warm-up); "
                         "settlement mean over the window has variance sigma^2 * (tau_pre + W/3)",
        "F2_student_t": "F1 with Student-t innovations, degrees of freedom fitted on exploration (index_only_split)",
        "F3_bootstrap": "4000 simulated paths from the last 60 min of 1 s index returns (block length 10 s), "
                        "exact window averaging",
        "R1_residual": "logistic regression of the outcome on logit(market mid), logit(F1), tau, distance/vol, "
                       "30 s and 120 s index momentum, spread, top-of-book depth; fit on quote exploration only",
        "references": "RF and E2 out-of-sample predictions at the window start (stage 41 folds) where available",
        "not_used": {"GARCH/EGARCH": "arch package not installed; EWMA kept as the conditional-volatility control",
                     "quantile regression": "stage 41 N1 quantiles were already calibrated; no new information"},
    },
    "hypotheses": {
        "MI1_market_calibration": "market mid is miscalibrated: recalibration slope != 1 or intercept != 0 "
                                  "(logistic recalibration, contract-clustered block bootstrap by hour)",
        "MI2_fair_beats_market": "Brier of F1/F2/F3 < Brier of market mid on the same decision points",
        "MI3_residual_beats_market": "R1 log loss < market log loss on the same decision points",
        "MI4_economic_edge": "policy BUY side s if p_low(s) - all-in cost(s) >= 0.02 (p_low = p - 1.645 * se, se from "
                             "the exploration calibration), costs from the book walked for the stake: mean net per "
                             "contract > 0 in every fee scenario, one decision per contract (earliest qualifying offset)",
        "MI5_quote_lag": "index moves predict contract mid changes at lags >= 1 s beyond lag 0 (lagged regression on "
                         "receive-time-aligned 1 s grids); executable only if the ask at decision time still allows it",
        "MI6_up_down_consistency": "crossed or locked books (Up bid >= Up ask) occur; any such gap is theoretical unless "
                                   "both legs are executable at the same receive time",
        "MI7_liquidity": "share of decision points where 1 USDT can be bought within 0.05 of the best ask; "
                         "cost slope for 1, 5, 10 USDT; trades absent vs quotes present",
        "MI8_entry_timing": "MI2 and MI4 by decision offset",
        "MI9_reaction": "mid response to 30 s index momentum and to realised volatility (descriptive, exploration only)",
    },
    "tests": {
        "unit": "contract (one outcome) - offsets of one contract are dependent; bootstrap resamples hours (blocks)",
        "bootstrap": {"block": "1 hour", "replicates": 2000},
        "multiplicity": "Holm over models x offsets inside each hypothesis; alpha 0.05 one-sided",
        "economic_claim": "MI4 positive in all fee scenarios, Holm-adjusted, on confirmation only",
        "index_only": "MI2-type comparison of F1/F2/F3 vs a 0.5 + tie-prior baseline on index_only_split confirmation",
    },
    "stake_2": {
        "risk_level": "R1 (max stake 10% of capital, drawdown stop 20%) from protocol39; never higher",
        "fraction": "0.5 x Kelly for a binary share bought at all-in cost c: f = (p_low - c) / (1 - c)",
        "caps": {"max_open_exposure": .25, "same_symbol_open": 1, "max_book_share": .5},
        "min_stake": 1.0, "rule": "below 1 USDT -> HOLD; never rounded up; no all-in; no martingale; "
                                  "not applied to existing accounts",
    },
    "simulator_statuses": ["HOLD", "SIGNAL", "ORDER_NOT_FILLED", "PARTIALLY_FILLED", "FILLED", "WIN", "LOSS",
                           "CANCELLED", "DATA_UNAVAILABLE"],
    "admission": "no shadow or Paper admission from exploration; a candidate needs a passed confirmatory MI4 and the "
                 "owner's decision; existing Paper criteria (>= 300 decisive per model) unchanged",
    "growth_10_100": "recomputed only after a passed MI4, from its empirical cost, win and signal-rate distributions",
}


def digest():
    return hashlib.sha256(json.dumps(PROTOCOL, sort_keys=True).encode()).hexdigest()[:16]
