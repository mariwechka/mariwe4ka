# Architecture

## Goals, in priority order

1. Capital safety: paper by default, an independent risk engine with the last word, live trading behind several independent gates.
2. Verifiability: every decision is stored with its reasons; backtests are honest (costs, baselines, out-of-sample).
3. Reliable execution: write-ahead orders, idempotent client ids, crash recovery, reconciliation with the venue.
4. Transparency: the panel and Telegram show why the system did (or did not do) something.
5. Resilience: reconnecting data feeds, health checks, automatic restarts, backups.

## Processes

```
                 ┌───────────── VPS (docker compose) ─────────────┐
 browser ─HTTPS─▶│ web (Caddy: TLS, static panel, /api proxy)      │
                 │   │                                              │
                 │   ▼                                              │
                 │ api (FastAPI) ──┐        ┌── telegram (bot)      │
                 │                 ▼        ▼                       │
                 │            PostgreSQL ◀──┴──── worker ◀── exchange REST/WebSocket
                 │                 ▲               │                │
                 │                 └──── Redis ◀───┘ (event pub/sub)│
                 │ backup (daily pg_dump) · autoheal (restarts unhealthy)│
                 └──────────────────────────────────────────────────┘
```

* **worker** (`backend/service.py`) is the only process that trades. It owns the risk state and the exchange connection.
* **api** and **telegram** never talk to the exchange for trading. They write *requests* (pause, kill, reset, mode change, close position) into the `kv` table; the worker applies them within ~2 s. So a Telegram command or a panel click goes through exactly the same checks as everything else.
* **Redis** carries events (trade opened, breaker tripped, …) from the worker to the API WebSocket and the Telegram notifier. Without `REDIS_URL` (tests, single-process dev) the bus is in-memory.
* **research** (`research/agent.py`, stage 19) runs 24/7 in its own CPU-capped container as three loops: hourly research cycle (data refresh + quality check → hypothesis registry `research_hypotheses` → experiments with the unchanged protocol → forward-test candidates → studies → report), live loop every 15 s (forward tests, Small Capital Challenge profiles, prediction resolution) and an order-book recorder every 30 s. Virtual positions live in `virtual_accounts` / `virtual_trades` / `virtual_events` and are filled only against the live OKX public order book (`research/market.py`); nothing is ever sent to an exchange. It never touches trading state (its DB wrapper can only write `research_*` keys); its results become tradable only after the user approves a passed experiment in the panel.
* `python -m backend.main all` runs worker + api + bot in one process for development.

## How a strategy becomes tradable

```
research loop ─▶ Optuna on DEVELOPMENT (60 %) ─▶ best config on VALIDATION (20 %) ── fail ─▶ rejected (holdout untouched)
                                                        │ pass
                                                        ▼
                 HOLDOUT (20 %) + bootstrap CI + deflated Sharpe (all trials ever) + cost x1.5/slippage x2 + ±20 % params
                 + walk-forward re-optimisation + Monte Carlo drawdown + market-state edge + Holm across all tests
                                                        │ all pass
                                                        ▼
                 status "passed" ─▶ user approves in Research Lab (password) ─▶ worker trades it ONLY in its validated
                 market states; anything else ─▶ HOLD "no validated strategy for the current market state"
```

## Data flow of one decision

```
exchange ──WS order book──▶ MarketDataCollector.snapshots          (quotes, spread, depth, imbalance, funding, OI)
         ──REST closed bars─▶ MarketDataCollector.frames[sym, tf]    (gap backfill, dedupe, unclosed bar dropped)
                                   │ every closed bar of DECISION_TIMEFRAME
                                   ▼
            quality checks (market_data/quality.py) ── any issue ──▶ HOLD "data quality check failed"
                                   ▼
            indicators.ta.compute_all (causal)  +  patterns.detect_regime
                                   ▼
            market state (research/regime.py) ──▶ approved validated strategies for that state (none ─▶ HOLD)
            [paper only, opt-in: legacy 8-strategy vote]
            strategies ──▶ Signal(direction, strength, reasons, entry, invalidation, SL, TP, risk, horizon)
                                   ▼
            DecisionEngine: regime-weighted vote, ≥2 rule-based strategies agree, costs vs expected move,
                            reward/risk, no shorts on spot, ML may veto (never trigger) ──▶ Decision + explanation
                                   ▼
            RiskEngine.evaluate: halts, one position per symbol, quote age, spread, depth, position sizing
                                   ▼
            ExecutionEngine.open_position: permission re-check, write-ahead order, send, confirm fill,
                                           exchange OCO stop-loss/take-profit (OKX testnet/live)
                                   ▼
            positions table ──▶ every cycle: trailing stop, SL/TP check on live quotes, reconcile
```

Every evaluation, including HOLD, is stored in `decisions` with the full signal set, scores, costs and the risk verdict.

## Components

| Directory | Responsibility |
|---|---|
| `core/` | Domain types, settings from env, logging with secret masking, event bus. No I/O besides config. |
| `exchange_adapters/` | `ExchangeAdapter` interface; `CCXTAdapter` (OKX/Binance/Bybit/… REST + WebSocket, sandbox = testnet); `MT5Adapter` (official MetaTrader5 package, Windows only, untested); factory. |
| `market_data/` | Async collector and validation (gaps, duplicates, OHLC consistency, staleness, unclosed bars). |
| `indicators/` | RSI, MACD, EMA, SMA, Bollinger, ATR, ADX, VWAP, Stochastic RSI, OBV, volume profile, support/resistance; regime, breakouts, false breakouts, divergences, volume anomalies, liquidity. |
| `strategies/` | Eight legacy strategies (paper-only comparison vote) and `validated.py`: the bridge that trades only research-validated, user-approved strategies in the market states where they showed an edge. |
| `research/` | Strategy Research Engine: OKX history downloader, numba simulator, 11 parametric strategies, market-state classifier, Optuna search on development data, independent validation (holdout, bootstrap, deflated Sharpe, Holm, walk-forward, cost/slippage stress, sensitivity, Monte Carlo, crash days, regimes), ML model study, order-book study, small-capital study, reports, 24/7 loop. |
| `machine_learning/` | Features, labels, chronological split with embargo, LightGBM + sigmoid calibration, evaluation vs baseline, predictor. |
| `decision_engine/` | Combines signals into LONG/SHORT/HOLD/CLOSE with explanation. |
| `risk_management/` | Limits, sizing, breaker, kill switch, trailing stops, anomaly detection. Pure logic, no I/O. |
| `execution_engine/` | Order lifecycle, idempotency, partial fills, recovery, reconciliation, exchange-native OCO stop-loss/take-profit per position (`sync_protection` every cycle). |
| `backtesting/` | Bar-by-bar backtester (same strategy/decision/risk code), metrics, baselines, walk-forward, stress tests, history loader. |
| `paper_trading/` | Paper exchange: virtual balance, fills by walking the real order book. |
| `telegram_bot/` | Bot API long polling, commands, notifications. |
| `database/` | SQLAlchemy models (PostgreSQL in production, SQLite in tests), Alembic migrations applied on start (advisory lock on PostgreSQL). |
| `monitoring/` | Resource metrics, container health checks. |
| `backend/` | FastAPI app, auth, trading service (worker), live gate, entry point. |
| `frontend/` | React + TypeScript panel. |
| `deployment/` | Dockerfiles, compose, Caddy, backup/restore/update, Ubuntu bootstrap. |

## Persistent state (`kv` table)

| Key | Written by | Meaning |
|---|---|---|
| `settings`, `strategies`, `decision_config`, `risk_limits` | API | configuration; `control.config_version` tells the worker to reload |
| `risk_limits_confirmed` | API | user confirmed the current limits (required for testnet/live) |
| `control.<field>` | API, bot, worker | `paused`, `kill`, `reset`, `desired_mode`, `config_version`; one row per field so concurrent writers never overwrite each other |
| `risk_state` | worker | peak/day/week equity, breaker, kill switch, recent risk events |
| `live_permission` | API, worker | user grant; revoked automatically on any breaker/kill in live mode |
| `paper_account` | worker | paper balances, positions, orders |
| `worker_status` | worker | heartbeat, equity, per-symbol analysis for the panel |
| `research_status` | research | state, heartbeat, current experiment, batch progress |
| `research_ml_study`, `research_orderbook_study`, `research_small_capital` | research | latest study results shown in the Research Lab |
| `research_live_status`, `research_reachability`, `research_predictions`, `research_alt_sources`, `research_alt_study` | research | stage 19: live-loop heartbeat, $10→$100 Monte Carlo, forecast quality, alt-data audit and study (Small Capital page) |

## Stack changes and why

| Requested | Used | Reason |
|---|---|---|
| Telegram library | Bot API over `httpx` | Eleven commands and notifications need two HTTP calls; no extra dependency. |
| WebSocket client | `ccxt.pro` (bundled in `ccxt`) | Same unified symbols/parsing as REST, reconnect handled in our loop. |
| Migrations | Alembic (`database/migrations`) | Applied automatically on start; databases created by the old `create_all` are stamped at revision 0001 and upgraded in place. |
| Optimisation | Optuna TPE | Requested; seeded for reproducibility. |
| Simulation speed | numba | Thousands of configurations per market in minutes; the detailed event backtester stays for single runs. |
| Password hashing lib | stdlib `hashlib.scrypt` | Memory-hard KDF in the standard library. JWT via PyJWT. |
| Charts | TradingView `lightweight-charts` | Purpose-built candlestick charts, small. |
| Reverse proxy | Caddy | Automatic Let's Encrypt HTTPS with a 20-line config. |
