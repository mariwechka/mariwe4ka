"""Stage 40 filters nominated for the shadow forward test (light module: imported by the shadow service)."""

# Nominated on 12.12.2026 (H5 for 10 and 15 min, H6 for 10 min); thresholds from all development rows (diag40),
# fixed before any forward data. The shadow service only flags them on each decision; E2 itself is unchanged.
FORWARD = {"H5_abnormal_volatility": {"atr_rel_low": 0.00018415973463561385, "atr_rel_high": 0.001611124700866639,
                                      "horizons": [10, 15]},
           "H6_liquidity_drop": {"volume_ratio_low": -1.766500174999237, "horizons": [10]}}


def forward_skips(row, horizon):
    """Flags of the nominated filters for one decision; None where the feature is missing."""
    out = {}
    atr, vol = (row or {}).get("atr_rel"), (row or {}).get("volume_ratio")
    h5, h6 = FORWARD["H5_abnormal_volatility"], FORWARD["H6_liquidity_drop"]
    if horizon in h5["horizons"]:
        out["H5_abnormal_volatility"] = None if atr is None or atr != atr else not h5["atr_rel_low"] <= atr <= h5["atr_rel_high"]
    if horizon in h6["horizons"]:
        out["H6_liquidity_drop"] = None if vol is None or vol != vol else vol < h6["volume_ratio_low"]
    return out
