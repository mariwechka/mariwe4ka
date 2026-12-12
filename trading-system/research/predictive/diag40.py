"""Check why H3, H4 and H9 left E2 unchanged, and fix the forward thresholds of the nominated H5/H6 filters.

Uses the cached out-of-fold RF (filters40 OOF) and the same E2 meta folds. Read-only; writes one JSON.
Run: python -m research.predictive.diag40 DATA OOF.pkl OUT.json
"""
import json
import sys

import numpy as np
import pandas as pd

from research.predictive import meta as M
from research.predictive import research as R


def main(data, oof_path, out):
    R.PANEL = R.load_panel(data)
    oof = pd.read_pickle(oof_path)
    rows = []
    for k in range(M.FIRST_TEST_FOLD, R.WF["folds"]):
        test = M.meta_fold(oof, k)
        wide = test.pivot_table(index=["ts", "symbol"], columns="h", values="p")
        sel = test[(test.meta >= M.META_MIN) & test.h.isin([10, 15])].copy()
        side = np.where(sel.p >= .5, 1, -1)
        agree = [(np.sign(wide.loc[(t, s)].to_numpy() - .5) == sd).sum() for t, s, sd in zip(sel.ts, sel.symbol, side)]
        f = R.PANEL.loc[sel.row.to_numpy(), ["exhaustion", "divergence", "roc15"]].to_numpy()
        rows.append(pd.DataFrame({"h": sel.h.to_numpy(), "agree": agree, "side": side, "exhaustion": f[:, 0],
                                  "divergence": f[:, 1], "roc15_sign": np.sign(f[:, 2])}))
    d = pd.concat(rows, ignore_index=True)
    dev = R.PANEL.loc[np.unique(oof.row.to_numpy()), ["atr_rel", "volume_ratio"]]
    doc = {"selected_rows": len(d),
           "agree_counts": d.agree.value_counts().sort_index().to_dict(),
           "exhaustion_run_ge5_with_trade": int(((np.sign(d.exhaustion) == d.side) & (d.exhaustion.abs() >= 5)).sum()),
           "divergence_nonzero": int((d.divergence != 0).sum()),
           "divergence_against_trade": int(((d.divergence != 0) & (np.sign(d.divergence) == -d.side)).sum()),
           "trade_with_roc15": float((d.side == d.roc15_sign).mean()),
           "forward_thresholds": {"atr_rel_p05": float(dev.atr_rel.quantile(.05)), "atr_rel_p95": float(dev.atr_rel.quantile(.95)),
                                  "volume_ratio_p10": float(dev.volume_ratio.quantile(.10)),
                                  "source": "all stage 38 development rows (folds 0-7), fixed before any forward data"}}
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, default=int)
    print(json.dumps(doc, default=int))


if __name__ == "__main__":
    main(*sys.argv[1:4])
