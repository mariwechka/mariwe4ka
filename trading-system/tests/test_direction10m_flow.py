from zipfile import ZipFile

import numpy as np
import pandas as pd
import pytest

from research.direction10m import MINUTE
from research.direction10m_flow import matched_features, minute_volumes
from tests.conftest import synthetic


def test_archive_buckets_signed_trade_sizes_and_deduplicates(tmp_path):
    first = 1_800_000_000_000
    csv = ("instrument_name,trade_id,side,size,created_time\n"
           f"BTC-USDT,1,BUY,1.5,{first + 59_999}\n"
           f"BTC-USDT,1,BUY,1.5,{first + 59_999}\n"
           f"BTC-USDT,2,sell,1,{first + 60_000}\n")
    path = tmp_path / "trades.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("trades.csv", csv)
    result = minute_volumes(path, "BTC-USDT")
    assert result.loc[first].to_dict() == {"buy": 1.5, "sell": 0.0}
    assert result.loc[first + MINUTE].to_dict() == {"buy": 0.0, "sell": 1.0}
    with pytest.raises(ValueError, match="invalid instrument"):
        minute_volumes(path, "ETH-USDT")


def test_comparison_uses_the_same_minutes_and_rejects_partial_flow():
    candles = synthetic(380, tf_min=1)
    ts = candles["ts"].astype("int64")
    volumes = pd.DataFrame({"buy": candles["volume"].to_numpy() * 0.75,
                            "sell": candles["volume"].to_numpy() * 0.25}, index=ts)
    missing = int(ts.iloc[290])
    volumes.loc[missing, "buy"] = 0
    end = int(ts.iloc[-1]) + MINUTE
    baseline, expanded, quality = matched_features(candles, volumes, end)
    pd.testing.assert_index_equal(baseline.index, expanded.index)
    assert quality["volume_verified_minutes"] == len(candles) - 1
    assert all(missing + delta * MINUTE not in expanded.index for delta in range(5))
    assert np.isclose(expanded.loc[missing + 5 * MINUTE, "taker_imbalance_5m"], 0.5)
    changed = volumes.copy()
    changed.loc[missing + 6 * MINUTE, ["buy", "sell"]] = changed.loc[missing + 6 * MINUTE, ["sell", "buy"]].to_numpy()
    _, future, _ = matched_features(candles, changed, end)
    pd.testing.assert_series_equal(expanded.loc[missing + 5 * MINUTE], future.loc[missing + 5 * MINUTE])
