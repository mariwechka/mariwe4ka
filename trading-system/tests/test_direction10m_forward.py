import numpy as np
import pandas as pd
import pytest

from research import direction10m_forward as forward
from research.direction10m import DURATION, MINUTE, Rules


def test_frozen_models_reject_overlap_and_changed_artifacts(monkeypatch):
    ts = 1_800_000_000_000 + np.arange(1500) * MINUTE
    frame = pd.DataFrame({"label": np.where(np.arange(len(ts)) % 3 == 0, -1, 1)}, index=ts)
    cutoff = int(ts[1200])
    seen = []

    def train(data, _kind):
        seen.append(data.index)
        return {"trained": int(data.index[-1])}

    monkeypatch.setattr(forward, "_train", train)
    monkeypatch.setattr(forward, "probabilities", lambda _model, frame: np.tile([0.20, 0.0, 0.80], (len(frame), 1)))
    frozen = forward.freeze(frame, frame, Rules(), cutoff)
    assert all(int(index[-1]) + DURATION < cutoff for index in seen)
    assert frozen["contents"]["last_known_outcome_ms"] <= cutoff
    with pytest.raises(ValueError, match="before the freeze cutoff"):
        forward.evaluate(frame, frame, frozen)
    later = frame.loc[cutoff:]
    assert forward.evaluate(later, later, frozen)["minutes"] == 300
    frozen["contents"]["rules"]["payout"] = 1.0
    with pytest.raises(ValueError, match="checksum"):
        forward.evaluate(later, later, frozen)


def test_paper_wallet_halts_after_twenty_percent_drawdown():
    result = forward.wallet([(1, -1)] * 25 + [(1, 1)] * 20, Rules())
    assert result["simulated_bets"] == 8
    assert result["end"] == pytest.approx(8.0)
    assert result["max_drawdown"] == pytest.approx(0.20)
    assert result["stop"] == "drawdown"
