"""Immediate benchmark on closed one-minute candles, separate from the live tape."""
import asyncio
import json

import numpy as np
from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from research.data import Downloader
from research.fixed_time import PAYOUTS, SYMBOLS


def _bench(frame):
    close, volume = frame["close"], frame["volume"]
    n = len(frame)
    split = int(n * 0.65)
    # Close-to-next-close is a bar proxy. No tick, order-book, or expiry prices are inferred.
    log = np.log(close)
    change = log.diff()
    features = np.column_stack([change, log.diff(3), log.diff(10), change.rolling(10).std(),
                                np.log1p(volume).diff(), close / close.rolling(10).mean() - 1])
    labels = np.where(close.shift(-1) > close, 2, np.where(close.shift(-1) < close, 0, 1))
    clean = np.isfinite(features).all(axis=1)
    consecutive = (frame["ts"].diff().rolling(10).min().eq(60_000)
                   & frame["ts"].diff().rolling(10).max().eq(60_000)
                   & frame["ts"].diff().shift(-1).eq(60_000)).to_numpy()
    clean &= consecutive
    train = np.flatnonzero(clean & (np.arange(n) < split - 1))
    hold = np.flatnonzero(clean & (np.arange(n) >= split))
    if len(train) < 100 or len(hold) < 40 or len(set(labels[train])) < 2:
        return {"status": "insufficient"}
    x, y = features[train], labels[train]
    test = features[hold]
    actual = labels[hold]
    remap = {label: index for index, label in enumerate(np.unique(y))}
    rng = np.random.default_rng(33)
    preds = {"random": rng.choice([0, 2], len(test)), "constant_up": np.full(len(test), 2),
             "constant_down": np.zeros(len(test), dtype=int),
             "continuation": np.where(test[:, 0] > 0, 2, np.where(test[:, 0] < 0, 0, 1)),
             "mean_reversion": np.where(test[:, 5] > 0, 0, np.where(test[:, 5] < 0, 2, 1))}
    from lightgbm import LGBMClassifier
    from xgboost import XGBClassifier
    from catboost import CatBoostClassifier

    models = {
        "logistic": make_pipeline(StandardScaler(), LogisticRegression(max_iter=500)),
        "gradient_boosting": GradientBoostingClassifier(n_estimators=45, max_depth=2, random_state=33),
        "lightgbm": LGBMClassifier(n_estimators=45, num_leaves=7, n_jobs=1, verbosity=-1, random_state=33),
        "xgboost": XGBClassifier(n_estimators=45, max_depth=2, n_jobs=1, random_state=33),
        "catboost": CatBoostClassifier(iterations=45, depth=3, verbose=False, thread_count=1, allow_writing_files=False, random_seed=33),
        "random_forest": RandomForestClassifier(n_estimators=45, max_depth=4, n_jobs=1, random_state=33),
    }
    probabilities = []
    for name, model in models.items():
        model.fit(x, [remap[v] for v in y])
        prediction = model.predict_proba(test)
        probs = np.zeros((len(test), 3))
        for label, index in remap.items():
            probs[:, label] = prediction[:, index]
        probabilities.append(probs)
        preds[name] = probs.argmax(axis=1)
    preds["ensemble"] = np.mean(probabilities, axis=0).argmax(axis=1)
    scores = {}
    for key, direction in preds.items():
        decided = (actual != 1) & (direction != 1)
        wins = (direction[decided] == actual[decided]).sum().item()
        losses = int(decided.sum()) - wins
        scores[key] = {"wins": wins, "losses": losses, "accuracy": wins / (wins + losses) if wins + losses else None,
                       "net_at_85_per_unit_stakes": (wins * 0.85 - losses) / len(test)}
    return {"train": len(train), "holdout": len(hold), "first_ms": int(frame["ts"].iloc[0]),
            "last_ms": int(frame["ts"].iloc[-1]), "scores": scores}


def sensitivity():
    """Assumptions for comparison only, not fitted to early live forecasts or a profit estimate."""
    rng = np.random.default_rng(33)
    out = []
    for payout in PAYOUTS:
        for stake in (0.10, 0.25):
            for center in (0.50, 0.55, 0.60):
                n = 2000
                # Vary skill across paths and correlate sequential outcomes within a path.
                p = rng.beta(center * 350, (1 - center) * 350, n)
                balance = np.full(n, 10.0)
                active = np.ones(n, dtype=bool)
                last = rng.random(n) < p
                reached_at = []
                peak = balance.copy()
                worst = np.zeros(n)
                for index in range(1, 2001):
                    win = rng.random(n) < (p * 0.85 + last * 0.15)
                    balance[active] += np.where(win[active], stake * payout / 100, -stake)
                    last = win
                    peak = np.maximum(peak, balance)
                    worst = np.maximum(worst, 1 - balance / peak)
                    reached = active & (balance >= 100)
                    reached_at.extend([index] * int(reached.sum()))
                    active &= ~reached & (balance + 1e-10 >= stake)
                    if not active.any():
                        break
                out.append({"payout": payout, "stake": stake, "assumed_win_rate": center,
                            "hit_share": len(reached_at) / n, "stake_unaffordable_share": float((balance + 1e-10 < stake).mean()),
                            "zero_balance_share": float((balance <= 1e-10).mean()),
                            "median_bets_on_hits": float(np.median(reached_at)) if reached_at else None,
                            "p95_drawdown": float(np.quantile(worst, 0.95))})
    return out


async def run():
    data = Downloader("./data")
    try:
        studies = {}
        for symbol in SYMBOLS:
            records = await data._get("/api/v5/market/candles", {"instId": symbol, "bar": "1m", "limit": "300"})
            earlier = await data._get("/api/v5/market/history-candles",
                                      {"instId": symbol, "bar": "1m", "limit": "100", "after": records[-1][0]})
            frame = data._rows(records + earlier).sort_values("ts").drop_duplicates("ts").reset_index(drop=True)
            studies[symbol] = _bench(frame)
        print(json.dumps({"studies": studies, "scenario_sensitivity": sensitivity()}, indent=2, allow_nan=False))
    finally:
        await data.close()


if __name__ == "__main__":
    asyncio.run(run())
