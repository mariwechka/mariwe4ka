"""Independent active Paper laboratory. Integer ledger and causal tick execution."""
import json
import math
import time

from research.fixed_lab_chart import Chart
from research.fixed_adaptive import choose_asset, closed_context, decide as decide_adaptive
from research.fixed_lab_signals import HORIZONS_MIN, STRATEGIES, VERSION, select_candidate, signal_factors
from research.fixed_lab_shadow import hypotheses
from research import fixed_adaptive_paper as execution
from research.fixed_time import ENTRY_MAX_MS, PAYOUTS, START, SYMBOLS, SETTLE_WINDOW_MS, trade_outcome

DELAY = 100
DEADLINE = 1800
MIN_CASH = 8_000_000
MAX_EXPOSURE = 1_500_000
MAX_ACTIVE = 12
SCANS_MS = 10_000
SHADOW = 2  # lab_accounts.stopped value: owner moved the account to shadow observation (stage 40)
FIXED_CONTROLS = {"adaptive_1m": 1, "adaptive_5m": 5, "adaptive_15m": 15}

DDL = """
CREATE TABLE IF NOT EXISTS lab_accounts (
  id TEXT PRIMARY KEY, strategy TEXT NOT NULL, balance INTEGER NOT NULL, peak INTEGER NOT NULL,
  stake INTEGER NOT NULL, payout INTEGER NOT NULL, max_dd REAL NOT NULL DEFAULT 0, stopped INTEGER NOT NULL DEFAULT 0,
  parameters TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lab_scans (
  symbol TEXT NOT NULL, issued_ms INTEGER NOT NULL, entry REAL NOT NULL, regime TEXT NOT NULL, data TEXT NOT NULL,
  PRIMARY KEY(symbol,issued_ms)
);
CREATE INDEX IF NOT EXISTS lab_scans_issued ON lab_scans(issued_ms);
-- stage 45: lets GROUP BY issued_ms,symbol stream in index order; without it each cohort read sorted ~0.5-1 GB in temp files
CREATE INDEX IF NOT EXISTS lab_scans_time_symbol ON lab_scans(issued_ms,symbol);
CREATE TABLE IF NOT EXISTS lab_forecasts (
  symbol TEXT NOT NULL, issued_ms INTEGER NOT NULL, minutes INTEGER NOT NULL, expires_ms INTEGER NOT NULL,
  direction TEXT NOT NULL, outcome TEXT, exit_ms INTEGER, exit REAL,
  PRIMARY KEY(symbol,issued_ms,minutes)
);
CREATE INDEX IF NOT EXISTS lab_forecasts_pending ON lab_forecasts(symbol,expires_ms) WHERE outcome IS NULL;
CREATE INDEX IF NOT EXISTS lab_forecasts_training ON lab_forecasts(symbol,minutes,issued_ms);
CREATE TABLE IF NOT EXISTS lab_bets (
  id INTEGER PRIMARY KEY, account TEXT NOT NULL, symbol TEXT NOT NULL, decision_ms INTEGER NOT NULL,
  minutes INTEGER NOT NULL, direction TEXT NOT NULL, stake INTEGER NOT NULL, payout INTEGER NOT NULL,
  reference REAL NOT NULL, model TEXT NOT NULL, regime TEXT NOT NULL, evidence TEXT NOT NULL,
  state TEXT NOT NULL, entry_ms INTEGER, entry_lag REAL, entry REAL, expires_ms INTEGER,
  exit_ms INTEGER, exit REAL, outcome TEXT, pnl INTEGER, balance_after INTEGER,
  UNIQUE(account,decision_ms)
);
CREATE UNIQUE INDEX IF NOT EXISTS lab_account_one_active ON lab_bets(account) WHERE state IN ('queued','open');
CREATE INDEX IF NOT EXISTS lab_bets_pending ON lab_bets(symbol,state,expires_ms);
CREATE TABLE IF NOT EXISTS lab_shadow_bets (
  id INTEGER PRIMARY KEY, account TEXT NOT NULL, symbol TEXT NOT NULL, decision_ms INTEGER NOT NULL,
  minutes INTEGER NOT NULL, direction TEXT NOT NULL, payout INTEGER NOT NULL, reference REAL NOT NULL,
  model TEXT NOT NULL, regime TEXT NOT NULL, evidence TEXT NOT NULL, state TEXT NOT NULL,
  entry_ms INTEGER, entry REAL, expires_ms INTEGER, exit_ms INTEGER, exit REAL, outcome TEXT, void_reason TEXT,
  UNIQUE(account,decision_ms)
);
CREATE UNIQUE INDEX IF NOT EXISTS lab_shadow_one_active ON lab_shadow_bets(account) WHERE state IN ('queued','open');
CREATE TABLE IF NOT EXISTS lab_reports (kind TEXT NOT NULL, bucket INTEGER NOT NULL, report TEXT NOT NULL,
  PRIMARY KEY(kind,bucket));
"""


def _json(obj):
    return json.dumps(obj, allow_nan=False, separators=(",", ":"))


def initialize_lab(db, *, active_execution=False):
    db.executescript(DDL)
    db.executescript(execution.DDL)
    accounts = [(name, name, 100_000, 85, None) for name in STRATEGIES]
    accounts += [(name, "adaptive", 100_000, 85, mins) for name, mins in FIXED_CONTROLS.items()]
    accounts += [(f"adaptive_{payout}pct", "adaptive", 100_000, payout, None) for payout in PAYOUTS if payout != 85]
    accounts.append(("adaptive_25c", "adaptive", 250_000, 85, None))
    with db:
        if "void_reason" not in {row["name"] for row in db.execute("PRAGMA table_info(lab_bets)")}:
            db.execute("ALTER TABLE lab_bets ADD COLUMN void_reason TEXT")
        launched = db.execute("SELECT min(decision_ms) FROM lab_bets").fetchone()[0] or int(time.time() * 1000)
        db.execute("INSERT OR IGNORE INTO metadata VALUES('lab_registered_ms',?)", (_json(launched),))
        for name, strategy, stake, payout, fixed in accounts:
            params = {"version": VERSION, "rule": STRATEGIES[strategy], "fixed_override": fixed,
                      "minimum_balance": MIN_CASH, "max_drawdown": .2, "entry_delay_ms": DELAY,
                      "entry_deadline_ms": DEADLINE}
            db.execute("INSERT OR IGNORE INTO lab_accounts(id,strategy,balance,peak,stake,payout,parameters) VALUES(?,?,?,?,?,?,?)",
                       (name, strategy, START, START, stake, payout, _json(params)))
        if active_execution:
            for name, policy in execution.ACCOUNTS.items():
                params = {"version": execution.VERSION, "policy": policy, "minimum_balance": MIN_CASH,
                          "max_drawdown": .2, "entry_delay_ms": DELAY, "entry_deadline_ms": DEADLINE,
                          "settlement_control": execution.SETTLEMENT_CONTROL}
                db.execute("""INSERT OR IGNORE INTO lab_accounts(id,strategy,balance,peak,stake,payout,parameters)
                              VALUES(?,?,?,?,?,?,?)""", (name, execution.STRATEGY, START, START, 100_000, 85, _json(params)))


def _close(db, row, outcome, ts=None, price=None, *, void_reason=None):
    execution.finish_control(db, row, bool(void_reason and void_reason != "no_tick_in_window"))
    pnl = (0 if outcome in ("VOID", "FLAT") else row["stake"] * row["payout"] // 100
           if outcome == row["direction"] else -row["stake"])
    balance = db.execute("SELECT balance,peak,max_dd FROM lab_accounts WHERE id=?", (row["account"],)).fetchone()
    equity = balance["balance"] + row["stake"] + pnl
    peak = max(equity, balance["peak"])
    drawdown = max(balance["max_dd"], 1 - equity / peak)
    db.execute("""UPDATE lab_bets SET state='closed',outcome=?,exit_ms=?,exit=?,pnl=?,balance_after=?,void_reason=?
                  WHERE id=?""", (outcome, ts, price, pnl, equity, void_reason, row["id"]))
    db.execute("UPDATE lab_accounts SET balance=?,peak=?,max_dd=?,stopped=max(stopped,?) WHERE id=?",
               (equity, peak, drawdown, int(equity <= MIN_CASH or drawdown >= .20 or equity >= 100_000_000), row["account"]))


def move_to_shadow(db, ids, reason, now_ms):
    """Owner-approved: stop new Paper bets once an account has nothing queued or open. Balance and history stay."""
    moved = []
    with db:
        for account in ids:
            row = db.execute("""UPDATE lab_accounts SET stopped=? WHERE id=? AND stopped=0 AND NOT EXISTS(
                SELECT 1 FROM lab_bets b WHERE b.account=lab_accounts.id AND b.state IN ('queued','open'))
                RETURNING balance""", (SHADOW, account)).fetchone()
            if row:
                moved.append({"id": account, "balance": row[0], "at_ms": now_ms, "reason": reason})
        if moved:
            old = db.execute("SELECT value FROM metadata WHERE key='lab_shadow_accounts'").fetchone()
            log = json.loads(old[0]) if old else []
            db.execute("INSERT OR REPLACE INTO metadata VALUES('lab_shadow_accounts',?)", (_json(log + moved),))
    return moved


def cancel_queued(db, cause):
    with db:
        db.execute("UPDATE lab_bets SET state='skipped',outcome=? WHERE state='queued'", (cause,))
        db.execute("UPDATE lab_shadow_bets SET state='skipped',outcome=? WHERE state='queued'", (cause,))


def match_tick(db, symbol, ts, price, lag, lower_now, *, coverage_gap=None):
    """Only an accepted, subsequent venue tick can open or settle a contract."""
    with db:
        for row in db.execute("SELECT * FROM lab_bets WHERE symbol=? AND state IN ('queued','open')", (symbol,)).fetchall():
            if row["state"] == "queued":
                if ts < row["decision_ms"] + DELAY:
                    if lower_now > row["decision_ms"] + DEADLINE:
                        db.execute("UPDATE lab_bets SET state='skipped',outcome='entry_timeout' WHERE id=?", (row["id"],))
                    continue
                if ts > row["decision_ms"] + DEADLINE or lower_now > row["decision_ms"] + DEADLINE:
                    reason = "entry_timeout"
                elif abs(price / row["reference"] - 1) > .0015:
                    reason = "entry_price_moved"
                else:
                    debit = db.execute("""UPDATE lab_accounts SET balance=balance-?
                          WHERE id=? AND stopped=0 AND balance>=? RETURNING balance""",
                                       (row["stake"], row["account"], row["stake"])).fetchone()
                    if debit:
                        db.execute("""UPDATE lab_bets SET state='open',entry_ms=?,entry_lag=?,entry=?,expires_ms=? WHERE id=?""",
                                   (ts, lag, price, ts + row["minutes"] * 60_000, row["id"]))
                        continue
                    reason = "account_limit"
                db.execute("UPDATE lab_bets SET state='skipped',outcome=? WHERE id=?", (reason, row["id"]))
            else:
                if coverage_gap and row["account"] in execution.ACCOUNTS:
                    db.execute("UPDATE lab_execution_control SET tick_ms=NULL,price=NULL WHERE bet_id=?", (row["id"],))
                if ts < row["expires_ms"] or not coverage_gap:
                    execution.record_control_tick(db, row, ts, price)
                if ts >= row["expires_ms"]:
                    valid = not coverage_gap and ts - row["expires_ms"] <= SETTLE_WINDOW_MS
                    _close(db, row, trade_outcome(row["entry"], price) if valid else "VOID",
                           ts if valid else None, price if valid else None,
                           void_reason=None if valid else coverage_gap or "no_tick_in_window")
        _match_shadow(db, symbol, ts, price, lower_now, coverage_gap)
        labels = db.execute("""SELECT f.issued_ms,f.minutes,f.expires_ms,s.entry
            FROM lab_forecasts f JOIN lab_scans s USING(symbol,issued_ms)
            WHERE f.symbol=? AND f.outcome IS NULL AND f.expires_ms<=?""", (symbol, ts)).fetchall()
        for row in labels:
            present = not coverage_gap and ts - row["expires_ms"] <= SETTLE_WINDOW_MS
            db.execute("UPDATE lab_forecasts SET outcome=?,exit=?,exit_ms=? WHERE symbol=? AND issued_ms=? AND minutes=?",
                       (trade_outcome(row["entry"], price) if present else "VOID", price if present else None,
                        ts if present else None, symbol, row["issued_ms"], row["minutes"]))


def _match_shadow(db, symbol, ts, price, lower_now, coverage_gap):
    """Same entry and settlement rules as lab_bets, without any balance."""
    for row in db.execute("SELECT * FROM lab_shadow_bets WHERE symbol=? AND state IN ('queued','open')", (symbol,)).fetchall():
        if row["state"] == "queued":
            if ts < row["decision_ms"] + DELAY:
                if lower_now > row["decision_ms"] + DEADLINE:
                    db.execute("UPDATE lab_shadow_bets SET state='skipped',outcome='entry_timeout' WHERE id=?", (row["id"],))
                continue
            if ts > row["decision_ms"] + DEADLINE or lower_now > row["decision_ms"] + DEADLINE:
                reason = "entry_timeout"
            elif abs(price / row["reference"] - 1) > .0015:
                reason = "entry_price_moved"
            else:
                db.execute("UPDATE lab_shadow_bets SET state='open',entry_ms=?,entry=?,expires_ms=? WHERE id=?",
                           (ts, price, ts + row["minutes"] * 60_000, row["id"]))
                continue
            db.execute("UPDATE lab_shadow_bets SET state='skipped',outcome=? WHERE id=?", (reason, row["id"]))
        elif ts >= row["expires_ms"]:
            valid = not coverage_gap and ts - row["expires_ms"] <= SETTLE_WINDOW_MS
            db.execute("UPDATE lab_shadow_bets SET state='closed',outcome=?,exit_ms=?,exit=?,void_reason=? WHERE id=?",
                       (trade_outcome(row["entry"], price) if valid else "VOID", ts if valid else None,
                        price if valid else None, None if valid else coverage_gap or "no_tick_in_window", row["id"]))


def sweep(db, lower_now, coverage_gaps):
    with db:
        db.execute("UPDATE lab_bets SET state='skipped',outcome='entry_timeout' WHERE state='queued' AND decision_ms<?",
                   (lower_now - DEADLINE,))
        # The event-time window is unchanged. Allow an eligible tick for another
        # symbol to arrive within the existing transport freshness budget.
        cutoff = lower_now - SETTLE_WINDOW_MS - ENTRY_MAX_MS
        for row in db.execute("SELECT * FROM lab_bets WHERE state='open' AND expires_ms<?", (cutoff,)).fetchall():
            _close(db, row, "VOID", void_reason=coverage_gaps.get(row["symbol"], "no_tick_in_window"))
        db.execute("UPDATE lab_forecasts SET outcome='VOID' WHERE outcome IS NULL AND expires_ms<?", (cutoff,))
        db.execute("UPDATE lab_shadow_bets SET state='skipped',outcome='entry_timeout' WHERE state='queued' AND decision_ms<?",
                   (lower_now - DEADLINE,))
        for row in db.execute("SELECT id,symbol FROM lab_shadow_bets WHERE state='open' AND expires_ms<?", (cutoff,)).fetchall():
            db.execute("UPDATE lab_shadow_bets SET state='closed',outcome='VOID',void_reason=? WHERE id=?",
                       (coverage_gaps.get(row["symbol"], "no_tick_in_window"), row["id"]))


class Laboratory:
    def __init__(self, db, seed, models, adaptive_models=None):
        self.db = db
        self.charts = {symbol: Chart() for symbol in SYMBOLS}
        self.seed = seed
        self.applied_seed = {}
        self.models = models
        self.adaptive_models = adaptive_models if adaptive_models is not None else {}
        self.last_scan = self.last_sweep = 0
        self.watch = dict.fromkeys(SYMBOLS)
        for symbol in SYMBOLS:
            self._watch(symbol)

    def _watch(self, symbol):
        row = self.db.execute("""SELECT min(wake) FROM (
            SELECT CASE WHEN b.state='queued' THEN b.decision_ms+?
                        WHEN a.strategy=? THEN b.expires_ms-? ELSE b.expires_ms END AS wake
            FROM lab_bets b JOIN lab_accounts a ON a.id=b.account WHERE b.symbol=? AND b.state IN ('open','queued')
            UNION ALL SELECT min(expires_ms) FROM lab_forecasts WHERE symbol=? AND outcome IS NULL
            UNION ALL SELECT CASE WHEN state='queued' THEN decision_ms+? ELSE expires_ms END FROM lab_shadow_bets
                      WHERE symbol=? AND state IN ('open','queued'))""",
                              (DELAY, execution.STRATEGY, SETTLE_WINDOW_MS, symbol, symbol, DELAY, symbol)).fetchone()
        self.watch[symbol] = row[0]

    def on_tick(self, symbol, ts, price, size, lag, lower_now, upper_now, tape, fresh, coverage_gaps, shadow_books=None):
        self.charts[symbol].tick(ts, price, size)
        if self.watch[symbol] is not None and ts >= self.watch[symbol]:
            match_tick(self.db, symbol, ts, price, lag, lower_now, coverage_gap=coverage_gaps.get(symbol))
            self._watch(symbol)
        coverage_gaps.pop(symbol, None)
        if upper_now - self.last_sweep >= 5000:
            sweep(self.db, lower_now, coverage_gaps)
            self.last_sweep = upper_now
        if upper_now - self.last_scan >= SCANS_MS:
            self.last_scan = upper_now
            self.scan(tape, upper_now, fresh, shadow_books)

    def scan(self, tape, now, fresh, shadow_books=None):
        from research.fixed_time import set_meta

        for symbol, frame in self.seed.items():
            if frame is not self.applied_seed.get(symbol):
                self.charts[symbol].seed(frame)
                self.applied_seed[symbol] = frame
        snapshots = {}
        adaptive = {}
        ui = {}
        for symbol, market in tape.items():
            if not (market.book and market.last_tick and fresh(market.book[0]) and fresh(market.last_tick[0])):
                continue
            ts, price, lag = market.last_tick
            peers = [other for other in tape.values() if other is not market]
            v = market.features(ts, price, peers)
            chart = self.charts[symbol]
            technical, bars = chart.chart_at(ts)
            moves = chart.momentum(ts, price)
            recent = [r for r in market.trades if r[0] >= ts - 15_000]
            depth = market.book[1] + market.book[2]
            micro = {"bid": market.lab_book[0], "ask": market.lab_book[1], "depth_quote": depth * price,
                     "spread": v[7], "book_depth_change": market.lab_book[2], "quote_speed": market.lab_book[3],
                     "microprice": (market.lab_book[1] * market.book[1] + market.lab_book[0] * market.book[2]) / depth if depth else price,
                     "trades_15s": len(recent), "flow": v[5], "imbalance": v[6], "realized_vol": v[4],
                     "peer_return": v[10], "acceleration": v[3], "quote_lag_ms": lag,
                     "volume_delta_15s": sum(r[2] * (1 if r[3] == "buy" else -1) for r in recent),
                     "cvd_window": sum(r[2] * (1 if r[3] == "buy" else -1) for r in market.trades)}
            regime, factors = signal_factors(technical, micro, moves, price)
            snapshot = {"issued_ms": now, "observed_tick_ms": ts, "price": price, "regime": regime,
                        "technical": technical, "micro": micro, "roc": moves, "signals": factors}
            if shadow_books and (research := hypotheses(snapshot, shadow_books[symbol].at(now))):
                snapshot["shadow"] = research
            if shadow_books:
                try:
                    adaptive[symbol] = decide_adaptive(
                        {**snapshot, "micro": {**micro, "peer_observations": sum(
                            bool(peer.last_tick and fresh(peer.last_tick[0])) for peer in peers)}},
                        closed_context(chart, ts), shadow_books[symbol].at(now), market.trades, self.adaptive_models)
                except (ArithmeticError, KeyError, TypeError, ValueError):
                    # A researcher must never prevent existing Paper decisions.
                    import logging
                    logging.getLogger(__name__).exception("adaptive shadow calculation failed for %s", symbol)
            snapshots[symbol] = snapshot
            if chart.current_minute:
                current = dict(zip(("t", "open", "high", "low", "close", "volume"), chart.current_minute))
                current["t"] //= 1000
                bars = [*bars, {**current, **dict.fromkeys(("ema21", "ema50", "bb_up", "bb_lo", "vwap", "rsi", "macd_hist"))}]
            ui[symbol] = {**snapshot, "candles": bars}
        if adaptive:
            choices = {policy: choose_asset(adaptive, policy) for policy in ("A", "B", "C")}
            ready = [symbol for symbol, row in adaptive.items() if row["controls"]]
            anchor = choices["C"] or min(ready, default=None)
            for symbol, research in adaptive.items():
                record = {**research, "chosen": [name for name, chosen in choices.items() if chosen == symbol],
                          "anchor": symbol == anchor, "selected_assets": choices,
                          "reference_price": snapshots[symbol]["price"]}
                snapshots[symbol]["adaptive_research"] = record
        with self.db:
            for symbol, snap in snapshots.items():
                self.db.execute("INSERT OR IGNORE INTO lab_scans VALUES(?,?,?,?,?)",
                                (symbol, now, snap["price"], snap["regime"], _json(snap)))
                direction = "UP" if snap["signals"]["regime"] > 0 else "DOWN" if snap["signals"]["regime"] < 0 else "HOLD"
                self.db.executemany("INSERT OR IGNORE INTO lab_forecasts VALUES(?,?,?,?,?,NULL,NULL,NULL)",
                                    [(symbol, now, m, now + m * 60_000, direction) for m in HORIZONS_MIN])
        decisions = self.decide(snapshots, now)
        with self.db:
            active = execution.active_decisions(self.db, snapshots, now)
        for symbol in SYMBOLS:
            self._watch(symbol)
        set_meta(self.db, "lab_latest", {"charts": ui, "decisions": decisions, "active_execution": active, "at_ms": now})

    def decide(self, snapshots, now):
        with self.db:
            candidates = self.db.execute("""SELECT * FROM lab_accounts a WHERE a.stopped=0 AND a.balance>=a.stake
                AND a.strategy<>? AND NOT EXISTS(SELECT 1 FROM lab_bets w WHERE w.account=a.id
                AND w.state IN ('open','queued')) ORDER BY a.id""", (execution.STRATEGY,)).fetchall()
            # Rotate opportunity ordering when accounts compete for the global exposure cap.
            shift = (now // SCANS_MS) % len(candidates) if candidates else 0
            used, exposure = self.db.execute("""SELECT count(*),coalesce(sum(b.stake),0) FROM lab_bets b
                JOIN lab_accounts a ON a.id=b.account WHERE a.strategy<>? AND b.state IN ('open','queued')""",
                                             (execution.STRATEGY,)).fetchone()
            decisions = {}
            for account in candidates[shift:] + candidates[:shift]:
                override = json.loads(account["parameters"])["fixed_override"]
                candidate, details = select_candidate(account["strategy"], snapshots, self.models, account["payout"], override)
                if not candidate:
                    decisions[account["id"]] = details
                    continue
                if used >= MAX_ACTIVE or exposure + account["stake"] > MAX_EXPOSURE:
                    decisions[account["id"]] = {"reason": "laboratory exposure cap"}
                    continue
                data = {**candidate, **details}
                reference = candidate["features"]["price"]
                inserted = self.db.execute("""INSERT OR IGNORE INTO lab_bets
                    (account,symbol,decision_ms,minutes,direction,stake,payout,reference,model,regime,evidence,state)
                    VALUES(:account,:symbol,:decision_ms,:minutes,:direction,:stake,:payout,:reference,:model,:regime,:evidence,'queued')""",
                    {**candidate, "account": account["id"], "decision_ms": now, "stake": account["stake"],
                     "payout": account["payout"], "reference": reference, "evidence": _json(data)}).rowcount
                if inserted:
                    decisions[account["id"]] = {key: candidate[key] for key in ("symbol", "minutes", "direction", "basis", "regime")}
                    used += 1
                    exposure += account["stake"]
            # Shadow accounts: the same rule decides; nothing is debited and no exposure is used.
            for account in self.db.execute("""SELECT * FROM lab_accounts a WHERE a.stopped=? AND NOT EXISTS(
                    SELECT 1 FROM lab_shadow_bets w WHERE w.account=a.id AND w.state IN ('open','queued'))""",
                                           (SHADOW,)).fetchall():
                override = json.loads(account["parameters"])["fixed_override"]
                candidate, details = select_candidate(account["strategy"], snapshots, self.models, account["payout"], override)
                if candidate:
                    self.db.execute("""INSERT OR IGNORE INTO lab_shadow_bets
                        (account,symbol,decision_ms,minutes,direction,payout,reference,model,regime,evidence,state)
                        VALUES(?,?,?,?,?,?,?,?,?,?,'queued')""",
                        (account["id"], candidate["symbol"], now, candidate["minutes"], candidate["direction"],
                         account["payout"], candidate["features"]["price"], candidate["model"], candidate["regime"],
                         _json({**candidate, **details})))
                    decisions[account["id"]] = {"shadow": True, **{key: candidate[key] for key in ("symbol", "minutes", "direction")}}
                else:
                    decisions[account["id"]] = {"shadow": True, **details}
        return decisions
