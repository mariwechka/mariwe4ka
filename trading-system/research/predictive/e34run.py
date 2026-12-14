"""Stage 45: one automatic E3/E4 fit once protocol40 readiness holds (research-autorun.ps1 starts it via research-job.ps1).

  python -m research.predictive.e34run FRAMES_DIR MICRO_LIVE OUT_JSON [BUNDLE]

Reads the live micro.sqlite3 only through an SQLite backup into a local temporary copy (a paused job must never hold a
lock on a collector's file). e34.train refuses (NotReady) before 14 days, coverage >= 95 % and stale <= 1 %; that refusal
is written as the result too. Never retrains over an existing result: the test segment is scored once.
"""
import json
import os
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from research.predictive import e34
from research.predictive import micro_models as MM


def load_frames(root):
    import pandas as pd
    return {p.stem.removeprefix("okx-"): pd.read_parquet(p) for p in sorted(Path(root).glob("okx-*.parquet"))}


def main(frames_dir, micro_live, out_json, bundle=None):
    out = Path(out_json)
    if out.exists() and json.loads(out.read_text()).get("status") == "trained":
        print("already trained; the test segment is not scored twice")
        return 0
    now = int(time.time())
    with tempfile.TemporaryDirectory() as work:
        micro = os.path.join(work, "micro.sqlite3")
        with closing(sqlite3.connect(f"file:{micro_live}?mode=ro", uri=True, timeout=60)) as src, \
                closing(sqlite3.connect(micro)) as dst:
            src.backup(dst)
        try:
            res = {"status": "trained", **e34.train(load_frames(frames_dir), micro, now, bundle)}
        except MM.NotReady as exc:
            res = {"status": "not_ready", "reason": str(exc)}
        snapshot_status = MM.readiness(micro, now)["symbols"]
    res.update(at_s=now, protocol="protocol40 MICRO_REQUIREMENTS", status_at_start=snapshot_status)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(res, indent=1, default=str))
    os.replace(tmp, out)
    print(res["status"])
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:5]))
