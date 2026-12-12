"""Stage 39 E5 bundle: RF for every expiry, fitted on the latest 60 + 10 days, shadow research only.
Also writes the 1-99% feature ranges of its training window, used by the shadow cycle to HOLD in untested states.
Run: python -m research.predictive.export_adaptive DATA OUT_DIR"""
import json
import sys
from pathlib import Path

from research.predictive import research as R
from research.predictive.bundle import export
from research.predictive.features import ALL_FEATURES


def main(data, out):
    out = Path(out)
    panel = R.load_panel(data)
    dev = json.loads((Path(data).parent / "stage38-out" / "research.json").read_text())["development"]["policies"]
    n_eff = dev["random_forest|adaptive"]["wins"] + dev["random_forest|adaptive"]["losses"]
    b = export(panel, "random_forest", out / "model_adaptive.json", status="research",
               evidence={"n_eff": n_eff, "source": "stage 38 development folds, RF adaptive",
                         "note": "fitted on the latest 70 days including the stage 38 holdout; shadow research only"})
    train = panel[(panel.ts >= b["train"][0]) & (panel.ts < b["train"][1])]
    ranges = {f: [float(train[f].quantile(.01)), float(train[f].quantile(.99))] for f in ALL_FEATURES
              if f in train and train[f].notna().any()}
    (out / "feature_ranges.json").write_text(json.dumps(ranges), encoding="utf-8")
    print(b["version"], sorted(b["horizons"]), "n_eff", n_eff, "ranges", len(ranges))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
