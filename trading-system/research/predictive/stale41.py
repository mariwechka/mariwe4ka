"""Stage 41: why order-book seconds go stale (book_lag_ms > 5 s). Nothing is deleted; episodes are only described.
    python -m research.predictive.stale41 MICRO_COPY OUT.json
"""
import itertools
import json
import sqlite3
import sys

STALE_MS = 5000


def episodes(rows):
    eps, cur = [], None
    for sec, lag in rows:
        if cur and sec - cur[1] <= 2:
            cur = [cur[0], sec, max(cur[2], lag)]
        else:
            if cur:
                eps.append(cur)
            cur = [sec, sec, lag]
    if cur:
        eps.append(cur)
    return eps


def main(path, out):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    data = db.execute("SELECT symbol, sec, book_lag_ms FROM seconds ORDER BY symbol, sec").fetchall()
    per, starts = {}, {}
    for sym, grp in itertools.groupby(data, key=lambda r: r[0]):
        grp = list(grp)
        stale = [(r[1], r[2]) for r in grp if r[2] is not None and r[2] > STALE_MS]
        eps = episodes(stale)
        starts[sym] = {e[0] for e in eps}
        per[sym] = {"rows": len(grp), "stale_rows": len(stale), "stale_share": round(len(stale) / max(len(grp), 1), 4),
                    "episodes": len(eps), "longest_s": max((e[1] - e[0] + 1 for e in eps), default=0),
                    "rows_in_longest": max((sum(1 for s, _ in stale if e[0] <= s <= e[1]) for e in eps), default=0)}
    syms = list(starts)
    shared = set.intersection(*[{s // 3 for s in starts[k]} for k in syms]) if syms else set()  # within ~3 s
    result = {"threshold_ms": STALE_MS, "symbols": per,
              "episodes_starting_together_on_all_symbols": len(shared),
              "episodes_total_first_symbol": len(starts[syms[0]]) if syms else 0,
              "interpretation": "episodes that start within the same seconds on every symbol are delivery or "
                                "processing stalls of the host, not quiet markets (each symbol trades independently)"}
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=1)
    return result


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1], sys.argv[2]), indent=1))
