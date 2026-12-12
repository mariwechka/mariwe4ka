"""Daily consistent copies of the SQLite research databases into the host backup folder (online backup API).

Sources are opened read-only; a copy is written to a temporary name and renamed, so a half-written file never
looks like a backup. Keeps the newest `keep` copies per database.
"""
import sqlite3
import time
from contextlib import closing
from pathlib import Path

KEEP = {"predictive": 14, "fixed_time": 7, "micro": 2}


def snapshot(data_dir, out_dir, now=None):
    data_dir, out_dir = Path(data_dir), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    made = []
    for stale in out_dir.glob("*.partial*"):  # left by an interrupted copy
        stale.unlink()
    for name, keep in KEEP.items():
        src = data_dir / f"{name}.sqlite3"
        if not src.is_file():
            continue
        dst = out_dir / f"{name}-{stamp}.sqlite3"
        tmp = dst.with_suffix(".partial")
        with closing(sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30)) as s, closing(sqlite3.connect(tmp)) as d:
            s.backup(d)  # one step: a WAL reader sees one consistent snapshot and never blocks the writer; stepped copies restart on every write
        tmp.replace(dst)
        made.append(dst.name)
        for old in sorted(out_dir.glob(f"{name}-*.sqlite3"))[:-keep]:
            old.unlink()
    return made
