"""Stage 44 pre-registration: adaptive position management and early exit for OKX Event Contracts (Up/Down 5/15 min).

Registered before any stage 44 analysis. Separate from ec42-v2 and ec43-v1, which stay frozen with their own
confirmations. Stage 44 explores on contracts expiring before 16.12.2026 (the same exploration archive as ec43; it is
not a confirmation sample of anyone), never reads 16-19.12 and confirms on its own live shadow records from 19.12.
Changing anything here needs a new VERSION. Research and shadow only: no orders, no keys, no Paper account, Live off.

Confirmed OKX rules (help pages read 13.12.2026; see docs/research/stage44/OKX_EXIT_RULES_44.md):
holders may sell shares on the order book at any time before the result is announced; limit and market orders exist;
a market sell is sized in shares; partial fills keep the filled part; realised PnL = (sell - buy) x qty - sell fee.
NOT published: the seconds before expiry when trading stops, post-only/IOC/FOK, order size limits for Up/Down.
"""
import hashlib
import json

VERSION = "ec44-v1"

PROTOCOL = {
    "base": "ec42-v2 fee scenarios and quote freshness, ec43-v1 F1 probability, error bar and timing grid (imported)",
    "data": {
        "exploration": "Up/Down contracts expiring before 2026-12-16 00:00 UTC (archives of ec41/ec42ws)",
        "exploration_end_ms": 1797379200000,
        "excluded": "2026-12-16 00:00 - 2026-12-19 00:00 UTC (ec42-v2 confirmation): never analysed by stage 44",
        "confirmation_start_ms": 1797638400000,  # 2026-12-19 00:00 UTC; ec44 shadow positions entered from here
        "confirmation_max_end_ms": 1800316800000,  # 2027-01-19 00:00 UTC: minimums not met -> INSUFFICIENT
        "confirmation_min": {"positions_per_cohort": 300, "maker_signals": 300, "price_rows": 5000},
        "confirmation_source": "ec44 live shadow records (positions entered and exit decisions logged before the "
                               "outcome); previous stages' confirmation samples are never used to tune anything",
        "no_lookahead": "a decision at time t uses index seconds <= t-1, books and trades received <= t",
    },
    "okx_rules": {
        "early_sale": "CONFIRMED (FAQ 03.09.2026, how-to 17.08.2026): sell on the book any time before the result",
        "sell_price": "single book: an Up holder sells into Up bids; a Down holder sells at 1 - Up ask",
        "partial_close": "implied by the PnL formula 'x quantity sold'; partial fills keep the filled part",
        "limit_orders": "CONFIRMED; FAQ tick 0.01 (books show 0.001, API change log 19.05.2026): limit prices are "
                        "placed on the 0.01 grid, the conservative reading",
        "exit_cutoff": "UNKNOWN: no exit after exp - W - 5 s (W = averaging window); after it WAIT_FOR_EXPIRY",
        "fees": "sell is a taker trade: K1 x price x (1 - price) per share, per ec42 scenario; settlement fee only on "
                "shares held to expiry",
    },
    "cohorts": {  # the same entries are managed by every exit policy (paired comparison), 1 USDT each, virtual
        "C1_engine": "first ec43 checkpoint whose per-share verdict qualifies (conservative EV >= 0.02 in every fee "
                     "scenario), the engine's side, regardless of the stake rule",
        "C2_favourite": "first fresh checkpoint where F1 of the favourite >= 0.85, buy the favourite",
        "C3_f1_first": "first fresh checkpoint of the contract, buy the side F1 favours (one per contract)",
        "entry": "taker, walk the asks of the side for 1 USDT in each fee scenario; skipped if any scenario cannot fill",
    },
    "exit": {
        "grid": "every 10 s checkpoint after entry while the book is fresh, until exp - W - 5 s",
        "decision_scenario": "primary fees decide; outcomes are reported in all three scenarios",
        "sale_value": "walk the bids for all shares still held (Down: 1 - asks), minus the taker fee; unsold "
                      "remainder of a thin book stays held",
        "hold_value": "p x (1 - settlement fee) per share, p = F1 of the held side; p_low/p_high = p -/+ 1.645 x 0.03",
        "policies": {
            "P0_hold": "hold to expiry (reference)",
            "P1_take_profit": "CLOSE when the sale value of the position >= 1.25 x amount spent",
            "P2_stop_loss": "CLOSE when the sale value of the position <= 0.50 x amount spent (and > 0)",
            "P3_ev_exit": "CLOSE when the sale value per share >= p_low x (1 - settlement fee): the market pays at "
                          "least the pessimistic hold value",
            "P4_regime": "CLOSE when the 60 s / EWMA volatility ratio >= 2.0 or the index crossed the strike >= 3 "
                         "times in 60 s",
            "P5_adaptive": "CLOSE when sale per share >= p_high x (1 - fee); PARTIAL_CLOSE of half (once) when it "
                           ">= p x (1 - fee); otherwise HOLD_POSITION",
        },
        "actions": ["HOLD_POSITION", "CLOSE_POSITION", "PARTIAL_CLOSE", "WAIT_FOR_EXPIRY"],
        "no_hindsight": "no exit time, threshold or policy is chosen after seeing outcomes; thresholds are fixed here",
    },
    "hypotheses": {
        "EX1_early_exit": "primary: on cohort C3, for policy k in P1..P5, the paired mean of (net_k - net_P0) per "
                          "USDT > 0; Holm over the five policies at alpha 0.05 one-sided, and it must hold in all "
                          "three fee scenarios. C1 and C2 are reported with the same test (secondary, no claim)",
        "EX2_holding_time": "descriptive: mean capital holding time and net per USDT-minute per policy",
        "CP1_contract_price": "ridge forecast of the 30 s change of the Up mid from index move, distance to strike "
                              "in sd units, time left, volatility ratio, spread, contract book imbalance, update "
                              "rate, mid - F1 and the last 30 s mid change has lower MSE than no-change; the "
                              "economic check buys at the ask and sells at the bid 30 s later only when the forecast "
                              "exceeds the round-trip cost; compared with F1's outcome log loss on the same rows",
        "MK1_maker_entry": "C1 and C3 signals entered by a virtual limit buy at the side's best bid rounded down to "
                           "0.01, alive 60 s then cancelled: (A) filled only if a trade prints strictly through the "
                           "limit; (B, hypothetical) also when traded volume at or through it exceeds the queue "
                           "ahead. Claim: net per USDT signalled > 0 under A in every maker fee scenario; adverse "
                           "selection = win rate of filled vs all signals",
        "SP1_spread": "descriptive: spread by symbol, series, UTC hour, life share, volatility tercile; share of "
                      "liquid checkpoints (spread <= 0.02/0.05/0.10/0.20); immediate round-trip cost per USDT",
        "DS4_stake": "descriptive: Dynamic Stake 4.0 replay; no new limit",
    },
    "maker_fees": {  # per share, negative = rebate; K x price x (1 - price)
        "primary": {"maker_k": -.009, "settlement_fee": 0.0, "source": "fee notice 29.04.2026"},
        "no_rebate": {"maker_k": 0.0, "settlement_fee": .02, "source": "rebate absent and FAQ settlement fee"},
        "as_taker": {"maker_k": .045, "settlement_fee": 0.0, "source": "stress: maker charged the taker rate"},
        "order_life_s": 60, "queue": "size resting at or better than the limit when placed, ahead of ours",
        "touch_is_not_fill": True,
    },
    "stake_4": {
        "rule": "half Kelly for a managed payoff: f = 0.5 x mu_low / E[r^2] per USDT, mu_low = 5 % bootstrap bound "
                "of the policy's net per USDT on exploration; x (1 - drawdown / 0.20); R1 caps unchanged (10 % "
                "stake, 20 % stop, 25 % open exposure, one per symbol, <= 50 % of the depth); cents rounded down",
        "min_stake": 1.0, "below_min": "HOLD, never rounded up", "all_in": "forbidden",
        "stake_3": "unchanged in the ec43 agent", "use": "research replay only; not used by any agent for money",
    },
    "growth": "10 -> 100 judged only from confirmed managed results; no Monte Carlo until EX1 or MK1 passes",
    "tests": {"unit": "position; block bootstrap over entry hours, 2000 replicates",
              "price_split": "chronological 60/40 with a 1 h purge inside exploration"},
    "admission": "no Paper account and no change to any risk limit from stage 44; a passed claim goes to the owner",
}


def digest():
    return hashlib.sha256(json.dumps(PROTOCOL, sort_keys=True).encode()).hexdigest()[:16]
