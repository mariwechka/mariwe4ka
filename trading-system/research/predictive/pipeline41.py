"""Stage 41 post-development steps in one governed job, strictly in order:
development summary -> replication of the nominated pairs (if any) -> sensitivity matrix -> event-contract simulator
-> dashboard summary. Every step writes its own file under /data, so a rerun skips finished steps.

  python -m research.predictive.pipeline41 /data
"""
import json
import sys
from pathlib import Path

from research.predictive import ai41, ecsim41, report41, sens41, summ41

EC_MODELS = ("random_forest", "logistic", "catboost", "n1_gru", "r1_hmm_rf", "m1_moe")


def main(data):
    d = Path(data)
    dev_sum = d / "stage41-dev-summary.json"
    if not dev_sum.is_file():
        summ41.main(d / "stage41-dev", dev_sum, "dev")
    nominated = json.loads(dev_sum.read_text(encoding="utf-8"))["nominated"]
    print("nominated:", nominated, flush=True)
    rep_sum = d / "stage41-rep-summary.json"
    if nominated and not rep_sum.is_file():
        models = tuple(sorted({k.split("|")[0] for k in nominated} | {"random_forest"}))
        ai41.main(d / "stage41-replication", d / "stage41-rep", range(0, 8), models,
                  d / "hf/chronos-bolt-small" if "p1_chronos" in models else None)
        summ41.main(d / "stage41-rep", rep_sum, "replication", nominated)
    sens = d / "stage41-sens.jsonl"
    sens41.main(sens)  # resumes: finished cells are skipped
    ec = d / "stage41-ec.json"
    if not ec.is_file():
        models = sorted(set(EC_MODELS) | {k.split("|")[0] for k in nominated})
        ecsim41.main(d / "stage38", d / "stage41-dev", d / "stage41-events-snapshot.sqlite3", ec, "+".join(models),
                     d / "stage41-ec-ticks.json")
    report41.main(dev_sum, rep_sum if rep_sum.is_file() else "-", d / "stage41-execution.json",
                  d / "stage41-void-trades.json", sens, d / "stage41-stale.json", d / "stage41_summary.json", ec)
    print("done", flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
