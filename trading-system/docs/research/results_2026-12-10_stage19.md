# Strategy research results (generated 2026-12-10 19:02 UTC)

Experiments: **658**, optimisation trials: **50120**, passed every independent check: **0**.

Acceptance criteria (pre-registered, see research/engine.py): validation and holdout each profitable after costs with PF ≥ 1.1; ≥ 100 out-of-sample trades; bootstrap 95% CI of the mean trade > 0; deflated Sharpe ≥ 0.95 over all trials ever run; profitable with fees ×1.5 and slippage ×2.0; ≥ 70% of ±20% parameter variants profitable; ≥ 60% walk-forward folds positive; Monte Carlo 95th pct drawdown ≤ 35%; an edge in at least one market state on development AND out-of-sample data; Holm correction across all independent tests.

## By strategy

| strategy | experiments | reached holdout | passed | median validation return | best validation return | median dev→val Sharpe drop |
|---|---|---|---|---|---|---|
| breakout | 42 | 4 | 0 | -13.0% | +76.9% | 1.40 |
| ensemble | 42 | 6 | 0 | -2.7% | +65.5% | 1.12 |
| lead_lag | 35 | 1 | 0 | -2.8% | +33.1% | 1.97 |
| liquidity_shock | 42 | 2 | 0 | -3.3% | +44.0% | 1.18 |
| mean_reversion | 42 | 4 | 0 | -8.5% | +39.2% | 2.41 |
| momentum | 42 | 8 | 0 | +0.1% | +79.3% | 0.85 |
| multi_timeframe | 42 | 9 | 0 | -9.8% | +128.1% | 1.62 |
| pullback | 42 | 2 | 0 | -2.4% | +28.4% | 1.73 |
| regime_switching | 42 | 1 | 0 | -58.7% | +23.6% | 1.33 |
| residual_reversion | 35 | 1 | 0 | -4.1% | +57.8% | 1.26 |
| session | 42 | 0 | 0 | -26.8% | +17.6% | 2.20 |
| trend_following | 42 | 6 | 0 | -15.9% | +60.9% | 1.34 |
| vol_squeeze | 42 | 3 | 0 | -4.9% | +83.1% | 1.85 |
| volatility_breakout | 42 | 5 | 0 | -8.8% | +153.1% | 1.20 |
| volume_imbalance | 42 | 5 | 0 | -1.6% | +76.5% | 1.28 |
| vwap_reversion | 42 | 2 | 0 | -15.0% | +11.1% | 2.07 |

## By timeframe

| timeframe | experiments | reached holdout | passed | median validation return |
|---|---|---|---|---|
| 1m | 94 | 0 | 0 | -4.0% |
| 3m | 94 | 4 | 0 | -6.2% |
| 5m | 94 | 4 | 0 | -6.0% |
| 15m | 94 | 2 | 0 | -11.3% |
| 30m | 94 | 12 | 0 | -9.6% |
| 1h | 94 | 22 | 0 | -4.7% |
| 4h | 94 | 15 | 0 | -0.2% |

## Why strategies were rejected (count of experiments per failed criterion)

| criterion | experiments |
|---|---|
| validation PF < 1.1 | 518 |
| validation loss after costs | 501 |
| too few trades | 286 |
| deflated Sharpe < 0.95 | 59 |
| bootstrap CI includes 0 | 58 |
| holdout PF < 1.1 | 50 |
| Monte Carlo drawdown | 49 |
| holdout loss after costs | 48 |
| walk-forward fails | 47 |
| fails cost stress | 36 |
| < 100 OOS trades | 35 |
| fragile parameters | 33 |
| no regime with edge | 20 |

## Passed every check

**None.** No configuration showed a statistically robust edge after costs.

## Reached the independent stage (59 experiments, best 30 by OOS return)

| # | strategy | market | tf | dev | validation | holdout | OOS PF | OOS Sharpe | OOS MaxDD | OOS trades | bootstrap CI (mean trade) | DSR | WF folds + | failed |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 11 | trend_following | ETH/USDT | 4h | +1524.4% | +41.7% | +71.4% | 2.01 | 0.88 | +41.0% | 59 | -0.4% … +4.8% | 0.01 | +40.0% | 6 |
| 162 | volatility_breakout | ETH/USDT | 30m | +18.2% | +60.0% | +18.6% | 1.59 | 1.87 | +15.4% | 162 | +0.1% … +0.7% | 0.01 | +60.0% | 1 |
| 134 | volume_imbalance | NEAR/USDT | 1h | +203.9% | +56.8% | +20.6% | 1.57 | 0.92 | +28.9% | 68 | -0.2% … +3.0% | 0.07 | +60.0% | 5 |
| 128 | multi_timeframe | DOGE/USDT | 1h | +181.2% | +86.7% | -4.7% | 1.40 | 0.90 | +36.5% | 100 | -0.4% … +2.0% | 0.03 | +40.0% | 6 |
| 29 | volatility_breakout | SOL/USDT | 4h | +4520.4% | +153.1% | -32.2% | 1.52 | 0.81 | +36.2% | 66 | -0.2% … +2.9% | 0.02 | +60.0% | 6 |
| 90 | volatility_breakout | ETH/USDT | 1h | +274.3% | +23.8% | +35.0% | 1.37 | 0.88 | +26.9% | 136 | -0.2% … +1.1% | 0.03 | +60.0% | 3 |
| 552 | vol_squeeze | NEAR/USDT | 1h | +28.3% | +81.8% | -8.2% | 1.81 | 1.14 | +20.0% | 56 | -0.0% … +2.3% | 0.10 | +60.0% | 6 |
| 19 | volume_imbalance | ETH/USDT | 4h | +716.2% | +76.5% | -14.1% | 1.30 | 0.54 | +48.1% | 85 | -0.9% … +2.2% | 0.05 | +20.0% | 7 |
| 25 | trend_following | SOL/USDT | 4h | +2039.9% | +60.9% | -7.1% | 1.25 | 0.57 | +54.3% | 76 | -1.3% … +2.5% | 0.14 | +40.0% | 7 |
| 184 | volatility_breakout | XRP/USDT | 30m | -13.0% | +30.7% | +12.4% | 1.24 | 0.95 | +27.0% | 190 | -0.2% … +0.6% | 0.00 | +20.0% | 4 |
| 95 | multi_timeframe | ETH/USDT | 1h | +541.3% | +43.0% | -2.6% | 1.41 | 0.53 | +40.8% | 71 | -0.8% … +3.0% | 0.00 | +20.0% | 7 |
| 206 | volume_imbalance | NEAR/USDT | 30m | +122.4% | +6.8% | +29.3% | 1.34 | 0.80 | +22.7% | 67 | -0.3% … +1.8% | 0.00 | +20.0% | 5 |
| 170 | momentum | SOL/USDT | 30m | +288.7% | +47.0% | -9.0% | 1.34 | 0.80 | +16.1% | 70 | -0.1% … +1.2% | 0.00 | +40.0% | 7 |
| 420 | breakout | NEAR/USDT | 3m | -21.2% | +72.8% | -23.1% | 1.40 | 1.70 | +33.4% | 98 | -0.5% … +1.9% | 0.00 | +0.0% | 8 |
| 92 | liquidity_shock | ETH/USDT | 1h | +76.0% | +17.8% | +11.7% | 2.02 | 1.39 | +5.7% | 63 | -0.0% … +0.8% | 0.03 | +60.0% | 5 |
| 216 | ensemble | NEAR/USDT | 30m | +113.5% | +12.0% | +15.3% | 1.28 | 0.74 | +19.1% | 72 | -0.3% … +1.2% | 0.11 | +60.0% | 4 |
| 12 | regime_switching | BTC/USDT | 4h | +105.9% | +23.6% | +4.2% | 1.17 | 0.51 | +17.5% | 183 | -0.2% … +0.5% | 0.14 | +60.0% | 4 |
| 108 | momentum | XRP/USDT | 1h | +117.1% | +31.5% | -4.3% | 1.21 | 0.47 | +32.6% | 103 | -0.4% … +1.2% | 0.01 | +40.0% | 7 |
| 213 | ensemble | ETH/USDT | 30m | +79.2% | +50.9% | -17.8% | 1.19 | 0.68 | +28.7% | 163 | -0.1% … +0.5% | 0.11 | +40.0% | 6 |
| 84 | trend_following | ETH/USDT | 1h | +211.3% | +28.3% | -4.0% | 1.21 | 0.53 | +26.4% | 89 | -0.5% … +1.1% | 0.01 | +20.0% | 7 |
| 28 | pullback | SOL/USDT | 4h | +271.5% | +28.4% | -6.2% | 1.18 | 0.47 | +22.9% | 64 | -0.6% … +1.1% | 0.06 | +0.0% | 7 |
| 120 | breakout | DOGE/USDT | 1h | +175.9% | +60.4% | -25.5% | 1.12 | 0.40 | +46.6% | 160 | -0.3% … +0.7% | 0.02 | +60.0% | 6 |
| 138 | multi_timeframe | NEAR/USDT | 1h | +172.1% | +4.8% | +13.8% | 1.19 | 0.39 | +26.5% | 79 | -0.4% … +1.4% | 0.03 | +20.0% | 5 |
| 86 | momentum | ETH/USDT | 1h | +157.6% | +35.3% | -12.4% | 1.17 | 0.43 | +15.9% | 90 | -0.2% … +1.0% | 0.01 | +40.0% | 7 |
| 569 | vol_squeeze | DOGE/USDT | 4h | +432.3% | +65.5% | -30.1% | 1.15 | 0.32 | +55.8% | 82 | -1.2% … +2.7% | 0.01 | +100.0% | 7 |
| 98 | momentum | SOL/USDT | 1h | +665.6% | +17.8% | -2.1% | 1.16 | 0.34 | +37.1% | 89 | -0.8% … +1.4% | 0.01 | +20.0% | 9 |
| 3 | momentum | BTC/USDT | 4h | +454.6% | +40.4% | -19.3% | 1.13 | 0.28 | +42.6% | 170 | -0.3% … +0.8% | 0.00 | +40.0% | 7 |
| 282 | multi_timeframe | NEAR/USDT | 15m | +44.2% | +3.9% | +2.3% | 1.09 | 0.31 | +25.0% | 115 | -0.4% … +0.7% | 0.00 | +40.0% | 7 |
| 167 | multi_timeframe | ETH/USDT | 30m | +122.3% | +23.8% | -14.6% | 1.08 | 0.27 | +30.2% | 101 | -0.5% … +0.6% | 0.00 | +60.0% | 8 |
| 106 | multi_timeframe | SOL/USDT | 1h | +4491.2% | +57.9% | -34.5% | 1.11 | 0.25 | +61.4% | 101 | -0.9% … +1.8% | 0.00 | +60.0% | 9 |

## Market states: share of time and next-bar return (full history, in-sample description)

| market | state | share | next-bar mean (bps) | t-stat | annualised vol |
|---|---|---|---|---|---|
| BTC/USDT 4h | high_volatility | 11% | +2.2 | +0.5 | 94% |
| BTC/USDT 4h | low_volatility | 15% | -0.7 | -0.4 | 42% |
| BTC/USDT 4h | range | 27% | +0.5 | +0.3 | 55% |
| BTC/USDT 4h | trend_down | 21% | +1.3 | +0.6 | 58% |
| BTC/USDT 4h | trend_up | 24% | +6.3 | +3.6 | 54% |
| BTC/USDT 4h | unknown | 1% | +9.1 | +0.6 | 81% |
| BTC/USDT 1h | high_volatility | 12% | +1.0 | +0.8 | 90% |
| BTC/USDT 1h | low_volatility | 15% | +0.5 | +1.1 | 42% |
| BTC/USDT 1h | range | 29% | +0.0 | +0.0 | 55% |
| BTC/USDT 1h | trend_down | 22% | +0.3 | +0.5 | 56% |
| BTC/USDT 1h | trend_up | 22% | +0.3 | +0.6 | 52% |
| DOGE/USDT 4h | anomaly | 4% | +22.9 | +1.0 | 267% |
| DOGE/USDT 4h | high_volatility | 11% | +29.1 | +2.7 | 208% |
| DOGE/USDT 4h | illiquid | 1% | -37.6 | -3.0 | 87% |
| DOGE/USDT 4h | low_volatility | 15% | -2.3 | -0.8 | 63% |
| DOGE/USDT 4h | range | 27% | -3.0 | -1.0 | 94% |
| DOGE/USDT 4h | trend_down | 24% | +0.4 | +0.1 | 96% |
| DOGE/USDT 4h | trend_up | 17% | +14.6 | +2.8 | 129% |
| DOGE/USDT 4h | unknown | 1% | +4.9 | +0.2 | 104% |
| DOGE/USDT 1h | high_volatility | 12% | +11.5 | +3.5 | 242% |
| DOGE/USDT 1h | low_volatility | 16% | -0.6 | -0.8 | 65% |
| DOGE/USDT 1h | range | 29% | -0.5 | -0.5 | 104% |
| DOGE/USDT 1h | trend_down | 25% | -0.3 | -0.3 | 112% |
| DOGE/USDT 1h | trend_up | 18% | +2.2 | +1.7 | 115% |
| ETH/USDT 4h | high_volatility | 11% | +4.6 | +0.8 | 121% |
| ETH/USDT 4h | low_volatility | 16% | -0.8 | -0.4 | 54% |
| ETH/USDT 4h | range | 28% | +3.8 | +1.8 | 69% |
| ETH/USDT 4h | trend_down | 21% | -3.0 | -1.1 | 75% |
| ETH/USDT 4h | trend_up | 22% | +7.1 | +2.9 | 72% |
| ETH/USDT 4h | unknown | 1% | +41.8 | +1.4 | 145% |
| ETH/USDT 1h | high_volatility | 12% | +3.2 | +2.1 | 116% |
| ETH/USDT 1h | low_volatility | 15% | +0.3 | +0.5 | 52% |
| ETH/USDT 1h | range | 29% | -1.0 | -1.6 | 71% |
| ETH/USDT 1h | trend_down | 22% | +0.6 | +0.8 | 73% |
| ETH/USDT 1h | trend_up | 22% | +0.8 | +1.1 | 69% |
| NEAR/USDT 4h | high_volatility | 12% | +12.3 | +1.3 | 178% |
| NEAR/USDT 4h | illiquid | 1% | -9.5 | -0.4 | 135% |
| NEAR/USDT 4h | low_volatility | 15% | -1.6 | -0.4 | 83% |
| NEAR/USDT 4h | range | 29% | +3.1 | +0.8 | 115% |
| NEAR/USDT 4h | trend_down | 21% | +1.7 | +0.4 | 103% |
| NEAR/USDT 4h | trend_up | 21% | +7.2 | +1.3 | 131% |
| NEAR/USDT 4h | unknown | 1% | +14.3 | +0.3 | 238% |
| NEAR/USDT 1h | high_volatility | 13% | +5.5 | +2.2 | 188% |
| NEAR/USDT 1h | low_volatility | 15% | -1.0 | -0.9 | 87% |
| NEAR/USDT 1h | range | 30% | +1.8 | +1.8 | 118% |
| NEAR/USDT 1h | trend_down | 21% | -1.1 | -1.0 | 107% |
| NEAR/USDT 1h | trend_up | 20% | +0.4 | +0.4 | 122% |
| SOL/USDT 4h | high_volatility | 10% | +14.9 | +1.4 | 182% |
| SOL/USDT 4h | low_volatility | 14% | +4.2 | +1.1 | 77% |
| SOL/USDT 4h | range | 29% | +6.2 | +1.7 | 106% |
| SOL/USDT 4h | trend_down | 23% | -4.0 | -1.1 | 97% |
| SOL/USDT 4h | trend_up | 23% | +9.9 | +2.4 | 110% |
| SOL/USDT 4h | unknown | 1% | -22.7 | -0.8 | 134% |
| SOL/USDT 1h | high_volatility | 12% | +5.0 | +2.1 | 182% |
| SOL/USDT 1h | low_volatility | 15% | -0.7 | -0.8 | 75% |
| SOL/USDT 1h | range | 28% | +1.2 | +1.3 | 103% |
| SOL/USDT 1h | trend_down | 22% | +0.7 | +0.7 | 98% |
| SOL/USDT 1h | trend_up | 22% | +1.2 | +1.1 | 104% |
| XRP/USDT 4h | high_volatility | 11% | +11.8 | +1.6 | 148% |
| XRP/USDT 4h | illiquid | 1% | -9.6 | -0.6 | 89% |
| XRP/USDT 4h | low_volatility | 17% | -1.4 | -0.6 | 59% |
| XRP/USDT 4h | range | 29% | +2.2 | +0.9 | 80% |
| XRP/USDT 4h | trend_down | 24% | -0.5 | -0.2 | 79% |
| XRP/USDT 4h | trend_up | 17% | +2.4 | +0.6 | 101% |
| XRP/USDT 4h | unknown | 1% | +16.6 | +0.7 | 121% |
| XRP/USDT 1h | high_volatility | 11% | +2.8 | +1.2 | 166% |
| XRP/USDT 1h | low_volatility | 16% | -1.1 | -1.5 | 64% |
| XRP/USDT 1h | range | 29% | +0.7 | +0.9 | 87% |
| XRP/USDT 1h | trend_down | 25% | +0.1 | +0.1 | 90% |
| XRP/USDT 1h | trend_up | 18% | +1.7 | +1.6 | 96% |

## All optimised strategies' trades by market state at entry (net of costs, whole sample)

| state | trades | mean net trade |
|---|---|---|
| trend_up | 88459 | +0.048% |
| range | 57649 | -0.058% |
| trend_down | 54737 | -0.106% |
| high_volatility | 34877 | +0.217% |
| low_volatility | 22775 | -0.059% |
| anomaly | 2322 | +0.748% |
| illiquid | 338 | +0.201% |
| unknown | 267 | +0.189% |

## Machine-learning study (test period, after costs)

| market | model | log-loss | baseline log-loss | ECE | trades | mean net trade | 95% CI | passes |
|---|---|---|---|---|---|---|---|---|
| BTC/USDT 4h | baseline_persistence | 1.0903 | 1.0904 | 0.055 | 893 | -0.214% | -0.3% … -0.1% | no |
| BTC/USDT 4h | logistic_regression | 1.0807 | 1.0904 | 0.027 | 23 | -0.553% | -1.8% … +0.7% | no |
| BTC/USDT 4h | random_forest | 1.0766 | 1.0904 | 0.036 | 24 | +0.013% | -0.5% … +0.6% | no |
| BTC/USDT 4h | xgboost | 1.0801 | 1.0904 | 0.033 | 30 | -0.089% | -0.9% … +0.6% | no |
| BTC/USDT 4h | lightgbm | 1.0817 | 1.0904 | 0.030 | 44 | -0.104% | -0.8% … +0.6% | no |
| BTC/USDT 4h | catboost | 1.0784 | 1.0904 | 0.033 | 47 | -0.180% | -0.8% … +0.4% | no |
| BTC/USDT 4h | hidden_markov_model | 1.0883 | 1.0904 | 0.046 | 355 | -0.284% | -0.5% … -0.1% | no |
| BTC/USDT 4h | ensemble | 1.0792 | 1.0904 | 0.031 | 34 | -0.723% | -1.5% … -0.1% | no |
| BTC/USDT 4h | ensemble_low_uncertainty | 1.0881 | 1.0904 | 0.049 | 112 | -0.383% | -0.8% … +0.0% | no |
| ETH/USDT 4h | baseline_persistence | 1.0747 | 1.0747 | 0.002 | 0 | +0.000% | +nan% … +nan% | no |
| ETH/USDT 4h | logistic_regression | 1.0680 | 1.0747 | 0.010 | 116 | +0.407% | -0.2% … +1.0% | no |
| ETH/USDT 4h | random_forest | 1.0663 | 1.0747 | 0.014 | 58 | +0.173% | -0.5% … +0.9% | no |
| ETH/USDT 4h | xgboost | 1.0688 | 1.0747 | 0.006 | 68 | +0.128% | -0.6% … +0.9% | no |
| ETH/USDT 4h | lightgbm | 1.0698 | 1.0747 | 0.010 | 141 | -0.224% | -0.7% … +0.2% | no |
| ETH/USDT 4h | catboost | 1.0679 | 1.0747 | 0.011 | 70 | +0.076% | -0.6% … +0.8% | no |
| ETH/USDT 4h | hidden_markov_model | 1.0745 | 1.0747 | 0.007 | 27 | +0.159% | -1.4% … +1.8% | no |
| ETH/USDT 4h | ensemble | 1.0677 | 1.0747 | 0.010 | 226 | -0.098% | -0.5% … +0.3% | no |
| ETH/USDT 4h | ensemble_low_uncertainty | 1.0719 | 1.0747 | 0.004 | 60 | -0.106% | -0.8% … +0.6% | no |
| SOL/USDT 4h | baseline_persistence | 1.0886 | 1.0873 | 0.019 | 688 | -0.292% | -0.5% … -0.1% | no |
| SOL/USDT 4h | logistic_regression | 1.0865 | 1.0873 | 0.018 | 35 | -0.286% | -1.3% … +0.8% | no |
| SOL/USDT 4h | random_forest | 1.0841 | 1.0873 | 0.020 | 23 | -0.939% | -2.2% … +0.5% | no |
| SOL/USDT 4h | xgboost | 1.0852 | 1.0873 | 0.021 | 25 | -0.546% | -2.0% … +1.0% | no |
| SOL/USDT 4h | lightgbm | 1.0861 | 1.0873 | 0.021 | 149 | -0.378% | -0.8% … +0.0% | no |
| SOL/USDT 4h | catboost | 1.0843 | 1.0873 | 0.020 | 52 | +0.048% | -0.9% … +1.0% | no |
| SOL/USDT 4h | hidden_markov_model | 1.0865 | 1.0873 | 0.015 | 558 | -0.125% | -0.3% … +0.1% | no |
| SOL/USDT 4h | ensemble | 1.0847 | 1.0873 | 0.021 | 249 | -0.097% | -0.4% … +0.2% | no |
| SOL/USDT 4h | ensemble_low_uncertainty | 1.0862 | 1.0873 | 0.009 | 35 | -0.025% | -0.8% … +0.7% | no |
| BTC/USDT 1h | baseline_persistence | 1.0922 | 1.0923 | 0.016 | 2132 | -0.172% | -0.2% … -0.1% | no |
| BTC/USDT 1h | logistic_regression | 1.0899 | 1.0923 | 0.008 | 145 | -0.385% | -0.7% … -0.1% | no |
| BTC/USDT 1h | random_forest | 1.0851 | 1.0923 | 0.003 | 195 | -0.063% | -0.2% … +0.1% | no |
| BTC/USDT 1h | xgboost | 1.0833 | 1.0923 | 0.002 | 171 | -0.251% | -0.4% … -0.1% | no |
| BTC/USDT 1h | lightgbm | 1.0831 | 1.0923 | 0.008 | 186 | -0.103% | -0.3% … +0.1% | no |
| BTC/USDT 1h | catboost | 1.0838 | 1.0923 | 0.004 | 186 | -0.183% | -0.3% … -0.0% | no |
| BTC/USDT 1h | hidden_markov_model | 1.0919 | 1.0923 | 0.015 | 157 | -0.318% | -0.6% … -0.0% | no |
| BTC/USDT 1h | ensemble | 1.0836 | 1.0923 | 0.007 | 608 | -0.183% | -0.3% … -0.1% | no |
| BTC/USDT 1h | ensemble_low_uncertainty | 1.0887 | 1.0923 | 0.016 | 642 | -0.249% | -0.3% … -0.2% | no |
| ETH/USDT 1h | baseline_persistence | 1.0859 | 1.0860 | 0.020 | 2133 | -0.165% | -0.2% … -0.1% | no |
| ETH/USDT 1h | logistic_regression | 1.0840 | 1.0860 | 0.034 | 100 | -0.301% | -0.7% … +0.1% | no |
| ETH/USDT 1h | random_forest | 1.0782 | 1.0860 | 0.031 | 138 | -0.226% | -0.5% … +0.1% | no |
| ETH/USDT 1h | xgboost | 1.0774 | 1.0860 | 0.032 | 144 | -0.141% | -0.4% … +0.1% | no |
| ETH/USDT 1h | lightgbm | 1.0786 | 1.0860 | 0.036 | 125 | -0.203% | -0.5% … +0.1% | no |
| ETH/USDT 1h | catboost | 1.0779 | 1.0860 | 0.030 | 575 | -0.286% | -0.4% … -0.2% | no |
| ETH/USDT 1h | hidden_markov_model | 1.0862 | 1.0860 | 0.020 | 35 | +0.338% | -0.5% … +1.2% | no |
| ETH/USDT 1h | ensemble | 1.0783 | 1.0860 | 0.039 | 143 | -0.293% | -0.6% … -0.0% | no |
| ETH/USDT 1h | ensemble_low_uncertainty | 1.0807 | 1.0860 | 0.030 | 170 | -0.104% | -0.3% … +0.1% | no |
| SOL/USDT 1h | baseline_persistence | 1.0941 | 1.0946 | 0.031 | 108 | -0.171% | -0.4% … +0.1% | no |
| SOL/USDT 1h | logistic_regression | 1.0924 | 1.0946 | 0.033 | 380 | -0.449% | -0.6% … -0.3% | no |
| SOL/USDT 1h | random_forest | 1.0910 | 1.0946 | 0.033 | 76 | -0.012% | -0.6% … +0.6% | no |
| SOL/USDT 1h | xgboost | 1.0899 | 1.0946 | 0.031 | 180 | -0.270% | -0.6% … +0.0% | no |
| SOL/USDT 1h | lightgbm | 1.0910 | 1.0946 | 0.021 | 193 | -0.307% | -0.6% … -0.0% | no |
| SOL/USDT 1h | catboost | 1.0906 | 1.0946 | 0.026 | 183 | -0.291% | -0.6% … -0.0% | no |
| SOL/USDT 1h | hidden_markov_model | 1.0948 | 1.0946 | 0.034 | 16 | +0.439% | -0.9% … +1.7% | no |
| SOL/USDT 1h | ensemble | 1.0904 | 1.0946 | 0.034 | 181 | -0.216% | -0.5% … +0.1% | no |
| SOL/USDT 1h | ensemble_low_uncertainty | 1.0933 | 1.0946 | 0.027 | 117 | -0.633% | -1.0% … -0.3% | no |
| BTC/USDT 15m | baseline_persistence | 1.0852 | 1.0854 | 0.001 | 2352 | -0.162% | -0.2% … -0.1% | no |
| BTC/USDT 15m | logistic_regression | 1.0818 | 1.0854 | 0.001 | 1173 | -0.173% | -0.2% … -0.1% | no |
| BTC/USDT 15m | random_forest | 1.0794 | 1.0854 | 0.012 | 690 | -0.182% | -0.2% … -0.1% | no |
| BTC/USDT 15m | xgboost | 1.0782 | 1.0854 | 0.015 | 415 | -0.192% | -0.3% … -0.1% | no |
| BTC/USDT 15m | lightgbm | 1.0799 | 1.0854 | 0.022 | 165 | -0.261% | -0.4% … -0.1% | no |
| BTC/USDT 15m | catboost | 1.0786 | 1.0854 | 0.019 | 408 | -0.173% | -0.3% … -0.1% | no |
| BTC/USDT 15m | hidden_markov_model | 1.0843 | 1.0854 | 0.013 | 486 | -0.193% | -0.3% … -0.1% | no |
| BTC/USDT 15m | ensemble | 1.0785 | 1.0854 | 0.013 | 378 | -0.236% | -0.3% … -0.1% | no |
| BTC/USDT 15m | ensemble_low_uncertainty | 1.0823 | 1.0854 | 0.010 | 216 | -0.265% | -0.4% … -0.1% | no |
| ETH/USDT 15m | baseline_persistence | 1.0912 | 1.0916 | 0.016 | 0 | +0.000% | +nan% … +nan% | no |
| ETH/USDT 15m | logistic_regression | 1.0888 | 1.0916 | 0.003 | 1408 | -0.168% | -0.2% … -0.1% | no |
| ETH/USDT 15m | random_forest | 1.0870 | 1.0916 | 0.008 | 166 | -0.229% | -0.4% … -0.0% | no |
| ETH/USDT 15m | xgboost | 1.0862 | 1.0916 | 0.008 | 174 | -0.266% | -0.5% … -0.1% | no |
| ETH/USDT 15m | lightgbm | 1.0872 | 1.0916 | 0.013 | 193 | -0.216% | -0.4% … -0.0% | no |
| ETH/USDT 15m | catboost | 1.0848 | 1.0916 | 0.004 | 186 | -0.065% | -0.2% … +0.1% | no |
| ETH/USDT 15m | hidden_markov_model | 1.0916 | 1.0916 | 0.018 | 610 | -0.177% | -0.3% … -0.1% | no |
| ETH/USDT 15m | ensemble | 1.0859 | 1.0916 | 0.004 | 171 | -0.198% | -0.4% … -0.0% | no |
| ETH/USDT 15m | ensemble_low_uncertainty | 1.0889 | 1.0916 | 0.004 | 425 | -0.182% | -0.3% … -0.1% | no |
| SOL/USDT 15m | baseline_persistence | 1.0826 | 1.0830 | 0.005 | 406 | -0.226% | -0.3% … -0.2% | no |
| SOL/USDT 15m | logistic_regression | 1.0814 | 1.0830 | 0.006 | 843 | -0.226% | -0.3% … -0.2% | no |
| SOL/USDT 15m | random_forest | 1.0806 | 1.0830 | 0.006 | 2079 | -0.223% | -0.3% … -0.2% | no |
| SOL/USDT 15m | xgboost | 1.0797 | 1.0830 | 0.002 | 111 | -0.069% | -0.4% … +0.2% | no |
| SOL/USDT 15m | lightgbm | 1.0798 | 1.0830 | 0.001 | 180 | -0.279% | -0.5% … -0.1% | no |
| SOL/USDT 15m | catboost | 1.0800 | 1.0830 | 0.003 | 104 | -0.081% | -0.4% … +0.3% | no |
| SOL/USDT 15m | hidden_markov_model | 1.0830 | 1.0830 | 0.016 | 1794 | -0.267% | -0.3% … -0.2% | no |
| SOL/USDT 15m | ensemble | 1.0799 | 1.0830 | 0.005 | 105 | -0.249% | -0.6% … +0.1% | no |
| SOL/USDT 15m | ensemble_low_uncertainty | 1.0813 | 1.0830 | 0.006 | 320 | -0.266% | -0.4% … -0.2% | no |

## Order-book study (forward data collected by the worker)

- BTC/USDT: 2708 snapshots, median spread 0.02 bps — no edge after costs (gross -2.16 bps vs cost 15.0 bps per round trip)
- DOGE/USDT: 2708 snapshots, median spread 2.09 bps — no edge after costs (gross +2.18 bps vs cost 23.0 bps per round trip)
- ETH/USDT: 2708 snapshots, median spread 0.07 bps — no edge after costs (gross -0.31 bps vs cost 15.0 bps per round trip)
- NEAR/USDT: 2708 snapshots, median spread 3.69 bps — no edge after costs (gross -1.12 bps vs cost 27.5 bps per round trip)
- SOL/USDT: 2708 snapshots, median spread 1.69 bps — no edge after costs (gross +2.95 bps vs cost 23.0 bps per round trip)
- XRP/USDT: 2708 snapshots, median spread 1.26 bps — no edge after costs (gross +2.56 bps vs cost 23.0 bps per round trip)

## Forward tests (frozen candidates, isolated research paper)

| account | started (UTC) | status | closed trades | return | PF | mean trade 95% CI | fees | open issues |
|---|---|---|---|---|---|---|---|---|
| #162 volatility_breakout ETH/USDT 30m | 2026-12-10 18:48 | running | 0 | — | — | — … — | 0.0000 | 0 / 100 forward trades |
| #90 volatility_breakout ETH/USDT 1h | 2026-12-10 18:48 | running | 0 | — | — | — … — | 0.0000 | 0 / 100 forward trades |
| #12 regime_switching BTC/USDT 4h | 2026-12-10 18:48 | running | 0 | — | — | — … — | — | not evaluated yet |
| #184 volatility_breakout XRP/USDT 30m | 2026-12-10 18:48 | running | 0 | — | — | — … — | 0.0000 | 0 / 100 forward trades |

## Small Capital Challenge profiles

| profile | run | status | equity | elapsed days | breaker |
|---|---|---|---|---|---|
| conservative | 1 | running | 10.0000 | 0.010 | — |
| balanced | 1 | running | 10.0000 | 0.010 | — |
| aggressive | 1 | running | 10.0000 | 0.010 | — |
| research_only | 1 | running | 10.0000 | 0.010 | — |

## Reachability of $100 from $10 (10000 paths per scenario)

bootstrap of historical out-of-sample trades of REJECTED candidates; assumes the future resembles that period. Zero hits in 10 000 paths is not proof of zero probability (95% upper bound 0.03% for that model).

| source | scenario | profile | horizon | position | trades | P($15) | P($25) | P($50) | P($75) | P($100) | P(<$1) | P(can't trade) | P(DD stop) | median final |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| #162 volatility_breakout ETH/USDT 30m (historical OOS) | as_measured | conservative | 7d | 22.7% | 1.9 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #162 volatility_breakout ETH/USDT 30m (historical OOS) | as_measured | conservative | 30d | 22.7% | 8.3 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.06 |
| #162 volatility_breakout ETH/USDT 30m (historical OOS) | as_measured | balanced | 7d | 25.0% | 1.9 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #162 volatility_breakout ETH/USDT 30m (historical OOS) | as_measured | balanced | 30d | 25.0% | 8.3 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.07 |
| #162 volatility_breakout ETH/USDT 30m (historical OOS) | as_measured | aggressive | 7d | 25.0% | 1.9 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #162 volatility_breakout ETH/USDT 30m (historical OOS) | as_measured | aggressive | 30d | 25.0% | 8.3 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.07 |
| #162 volatility_breakout ETH/USDT 30m (historical OOS) | as_measured | illustration_no_position_cap | 7d | 100.0% | 1.9 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #162 volatility_breakout ETH/USDT 30m (historical OOS) | as_measured | illustration_no_position_cap | 30d | 100.0% | 8.3 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.27 |
| #162 volatility_breakout ETH/USDT 30m (historical OOS) | zero_edge | conservative | 7d | 22.7% | 1.9 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #162 volatility_breakout ETH/USDT 30m (historical OOS) | zero_edge | conservative | 30d | 22.7% | 8.3 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $9.96 |
| #162 volatility_breakout ETH/USDT 30m (historical OOS) | zero_edge | balanced | 7d | 25.0% | 1.9 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #162 volatility_breakout ETH/USDT 30m (historical OOS) | zero_edge | balanced | 30d | 25.0% | 8.3 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $9.96 |
| #162 volatility_breakout ETH/USDT 30m (historical OOS) | zero_edge | aggressive | 7d | 25.0% | 1.9 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #162 volatility_breakout ETH/USDT 30m (historical OOS) | zero_edge | aggressive | 30d | 25.0% | 8.3 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $9.96 |
| #162 volatility_breakout ETH/USDT 30m (historical OOS) | zero_edge | illustration_no_position_cap | 7d | 100.0% | 1.9 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $9.98 |
| #162 volatility_breakout ETH/USDT 30m (historical OOS) | zero_edge | illustration_no_position_cap | 30d | 100.0% | 8.3 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $9.82 |
| #90 volatility_breakout ETH/USDT 1h (historical OOS) | as_measured | conservative | 7d | 8.5% | 1.1 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 100.00% | 0.00% | $10.00 |
| #90 volatility_breakout ETH/USDT 1h (historical OOS) | as_measured | conservative | 30d | 8.5% | 4.7 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 100.00% | 0.00% | $10.00 |
| #90 volatility_breakout ETH/USDT 1h (historical OOS) | as_measured | balanced | 7d | 17.0% | 1.1 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #90 volatility_breakout ETH/USDT 1h (historical OOS) | as_measured | balanced | 30d | 17.0% | 4.7 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.02 |
| #90 volatility_breakout ETH/USDT 1h (historical OOS) | as_measured | aggressive | 7d | 25.0% | 1.1 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #90 volatility_breakout ETH/USDT 1h (historical OOS) | as_measured | aggressive | 30d | 25.0% | 4.7 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.03 |
| #90 volatility_breakout ETH/USDT 1h (historical OOS) | as_measured | illustration_no_position_cap | 7d | 67.8% | 1.1 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #90 volatility_breakout ETH/USDT 1h (historical OOS) | as_measured | illustration_no_position_cap | 30d | 67.8% | 4.7 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.07 |
| #90 volatility_breakout ETH/USDT 1h (historical OOS) | zero_edge | conservative | 7d | 8.5% | 1.1 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 100.00% | 0.00% | $10.00 |
| #90 volatility_breakout ETH/USDT 1h (historical OOS) | zero_edge | conservative | 30d | 8.5% | 4.7 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 100.00% | 0.00% | $10.00 |
| #90 volatility_breakout ETH/USDT 1h (historical OOS) | zero_edge | balanced | 7d | 17.0% | 1.1 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #90 volatility_breakout ETH/USDT 1h (historical OOS) | zero_edge | balanced | 30d | 17.0% | 4.7 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $9.98 |
| #90 volatility_breakout ETH/USDT 1h (historical OOS) | zero_edge | aggressive | 7d | 25.0% | 1.1 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #90 volatility_breakout ETH/USDT 1h (historical OOS) | zero_edge | aggressive | 30d | 25.0% | 4.7 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $9.97 |
| #90 volatility_breakout ETH/USDT 1h (historical OOS) | zero_edge | illustration_no_position_cap | 7d | 67.8% | 1.1 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #90 volatility_breakout ETH/USDT 1h (historical OOS) | zero_edge | illustration_no_position_cap | 30d | 67.8% | 4.7 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $9.92 |
| #12 regime_switching BTC/USDT 4h (historical OOS) | as_measured | conservative | 7d | 8.5% | 1.1 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 100.00% | 0.00% | $10.00 |
| #12 regime_switching BTC/USDT 4h (historical OOS) | as_measured | conservative | 30d | 8.5% | 4.7 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 100.00% | 0.00% | $10.00 |
| #12 regime_switching BTC/USDT 4h (historical OOS) | as_measured | balanced | 7d | 17.1% | 1.1 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 100.00% | 0.00% | $10.00 |
| #12 regime_switching BTC/USDT 4h (historical OOS) | as_measured | balanced | 30d | 17.1% | 4.7 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 100.00% | 0.00% | $10.00 |
| #12 regime_switching BTC/USDT 4h (historical OOS) | as_measured | aggressive | 7d | 25.0% | 1.1 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 100.00% | 0.00% | $10.00 |
| #12 regime_switching BTC/USDT 4h (historical OOS) | as_measured | aggressive | 30d | 25.0% | 4.7 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 100.00% | 0.00% | $10.00 |
| #12 regime_switching BTC/USDT 4h (historical OOS) | as_measured | illustration_no_position_cap | 7d | 68.4% | 1.1 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #12 regime_switching BTC/USDT 4h (historical OOS) | as_measured | illustration_no_position_cap | 30d | 68.4% | 4.7 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #12 regime_switching BTC/USDT 4h (historical OOS) | zero_edge | conservative | 7d | 8.5% | 1.1 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 100.00% | 0.00% | $10.00 |
| #12 regime_switching BTC/USDT 4h (historical OOS) | zero_edge | conservative | 30d | 8.5% | 4.7 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 100.00% | 0.00% | $10.00 |
| #12 regime_switching BTC/USDT 4h (historical OOS) | zero_edge | balanced | 7d | 17.1% | 1.1 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 100.00% | 0.00% | $10.00 |
| #12 regime_switching BTC/USDT 4h (historical OOS) | zero_edge | balanced | 30d | 17.1% | 4.7 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 100.00% | 0.00% | $10.00 |
| #12 regime_switching BTC/USDT 4h (historical OOS) | zero_edge | aggressive | 7d | 25.0% | 1.1 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 100.00% | 0.00% | $10.00 |
| #12 regime_switching BTC/USDT 4h (historical OOS) | zero_edge | aggressive | 30d | 25.0% | 4.7 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 100.00% | 0.00% | $10.00 |
| #12 regime_switching BTC/USDT 4h (historical OOS) | zero_edge | illustration_no_position_cap | 7d | 68.4% | 1.1 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #12 regime_switching BTC/USDT 4h (historical OOS) | zero_edge | illustration_no_position_cap | 30d | 68.4% | 4.7 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $9.93 |
| #184 volatility_breakout XRP/USDT 30m (historical OOS) | as_measured | conservative | 7d | 11.3% | 2.3 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #184 volatility_breakout XRP/USDT 30m (historical OOS) | as_measured | conservative | 30d | 11.3% | 9.8 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.02 |
| #184 volatility_breakout XRP/USDT 30m (historical OOS) | as_measured | balanced | 7d | 22.6% | 2.3 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #184 volatility_breakout XRP/USDT 30m (historical OOS) | as_measured | balanced | 30d | 22.6% | 9.8 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.04 |
| #184 volatility_breakout XRP/USDT 30m (historical OOS) | as_measured | aggressive | 7d | 25.0% | 2.3 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #184 volatility_breakout XRP/USDT 30m (historical OOS) | as_measured | aggressive | 30d | 25.0% | 9.8 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.04 |
| #184 volatility_breakout XRP/USDT 30m (historical OOS) | as_measured | illustration_no_position_cap | 7d | 90.3% | 2.3 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #184 volatility_breakout XRP/USDT 30m (historical OOS) | as_measured | illustration_no_position_cap | 30d | 90.3% | 9.8 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.15 |
| #184 volatility_breakout XRP/USDT 30m (historical OOS) | zero_edge | conservative | 7d | 11.3% | 2.3 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #184 volatility_breakout XRP/USDT 30m (historical OOS) | zero_edge | conservative | 30d | 11.3% | 9.8 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $9.97 |
| #184 volatility_breakout XRP/USDT 30m (historical OOS) | zero_edge | balanced | 7d | 22.6% | 2.3 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #184 volatility_breakout XRP/USDT 30m (historical OOS) | zero_edge | balanced | 30d | 22.6% | 9.8 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $9.94 |
| #184 volatility_breakout XRP/USDT 30m (historical OOS) | zero_edge | aggressive | 7d | 25.0% | 2.3 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $10.00 |
| #184 volatility_breakout XRP/USDT 30m (historical OOS) | zero_edge | aggressive | 30d | 25.0% | 9.8 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $9.94 |
| #184 volatility_breakout XRP/USDT 30m (historical OOS) | zero_edge | illustration_no_position_cap | 7d | 90.3% | 2.3 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $9.99 |
| #184 volatility_breakout XRP/USDT 30m (historical OOS) | zero_edge | illustration_no_position_cap | 30d | 90.3% | 9.8 | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0 (≤0.03%) | 0.00% | 0.00% | 0.00% | $9.76 |

## Forecast quality (resolved signals)

No resolved forecasts yet.

## Alternative data (funding, open interest, taker flow; dev 60 % / test 40 %, non-overlapping 4h holds)

| series | aligned hours | IC dev | IC test | test trades | mean net | verdict |
|---|---|---|---|---|---|---|
| BTC/USDT funding | 2239 | 0.018 | -0.068 | 124 | -0.1% | no edge after costs |
| BTC/USDT oi_chg | 1434 | -0.019 | -0.044 | 120 | -0.3% | no edge after costs |
| BTC/USDT taker_imb | 1435 | -0.019 | -0.038 | 74 | +0.0% | insufficient: 74 test trades < 100 |
| ETH/USDT funding | 2231 | -0.008 | -0.087 | 127 | -0.1% | no edge after costs |
| ETH/USDT oi_chg | 1434 | -0.032 | -0.013 | 110 | -0.4% | no edge after costs |
| ETH/USDT taker_imb | 1435 | 0.005 | -0.002 | 89 | +0.0% | insufficient: 89 test trades < 100 |
| SOL/USDT funding | 2231 | 0.015 | -0.121 | 102 | -0.7% | no edge after costs |
| SOL/USDT oi_chg | 1434 | 0.039 | -0.065 | 109 | -0.3% | no edge after costs |
| SOL/USDT taker_imb | 1435 | 0.011 | -0.029 | 103 | -0.1% | no edge after costs |
| XRP/USDT funding | 2231 | -0.014 | -0.053 | 88 | -0.2% | insufficient: 88 test trades < 100 |
| XRP/USDT oi_chg | 1434 | -0.057 | -0.097 | 113 | -0.2% | no edge after costs |
| XRP/USDT taker_imb | 1435 | 0.005 | 0.009 | 86 | -0.2% | insufficient: 86 test trades < 100 |
| DOGE/USDT funding | 2231 | -0.026 | -0.122 | 116 | +0.0% | no edge after costs |
| DOGE/USDT oi_chg | 1434 | 0.006 | -0.023 | 114 | -0.0% | no edge after costs |
| DOGE/USDT taker_imb | 1435 | -0.042 | 0.068 | 104 | -0.6% | no edge after costs |
| NEAR/USDT funding | 2231 | -0.057 | -0.055 | 125 | +0.2% | no edge after costs |
| NEAR/USDT oi_chg | 1434 | -0.020 | 0.023 | 104 | -0.3% | no edge after costs |
| NEAR/USDT taker_imb | 1435 | 0.040 | -0.018 | 104 | -0.3% | no edge after costs |

## Data sources

| source | available | request ms | freshness s | on disk since | leakage rule |
|---|---|---|---|---|---|
| OHLCV candles | True | 177 | 3148 | — | closed bars only (confirm=1); signal on close, fill afterwards |
| order book | True | 211 | 0 | — | no history from OKX: collected forward by this system |
| funding rate | True | 183 | 10348 | 2026-09-08 | used from its settlement time |
| open interest (1H) | True | 236 | 3149 | 2026-10-11 | row t used from t+1h |
| taker buy/sell volume (1H) | True | 188 | 3149 | 2026-10-11 | row t used from t+1h |
| liquidations | True | 197 | 62 | 2026-12-10 | recent orders only (no deep history): collected forward |
| OKX announcements | True | 266 | 117138 | — | publication time; mostly listings/delistings of other coins |
| news (third-party) | False | — | — | — | not used: no free, keyless, timestamped source; scraping not allowed |

## Hypothesis registry

| family | queued | done | skipped | failed |
|---|---|---|---|---|
| breakout | 0 | 42 | 0 | 0 |
| lead_lag | 0 | 35 | 7 | 0 |
| liquidity_shock | 0 | 42 | 0 | 0 |
| mean_reversion | 0 | 42 | 0 | 0 |
| momentum | 0 | 42 | 0 | 0 |
| multi_timeframe | 0 | 42 | 0 | 0 |
| pullback | 0 | 42 | 0 | 0 |
| regime_switching | 0 | 42 | 0 | 0 |
| residual_reversion | 0 | 35 | 7 | 0 |
| session | 0 | 42 | 0 | 0 |
| trend_following | 0 | 42 | 0 | 0 |
| vol_squeeze | 0 | 42 | 0 | 0 |
| volatility_breakout | 0 | 42 | 0 | 0 |
| volume_imbalance | 0 | 42 | 0 | 0 |
| vwap_reversion | 0 | 42 | 0 | 0 |
