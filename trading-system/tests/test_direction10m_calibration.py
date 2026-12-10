import numpy as np
import pandas as pd
import pytest

from research import direction10m_calibration as calibration
from research.direction10m import DURATION, MINUTE, Rules


def test_temperature_corrects_overconfidence_without_changing_the_arrow():
    raw = np.tile([0.10, 0.0, 0.90], (100, 1))
    outcomes = np.array([2] * 60 + [0] * 40)
    temperature = calibration.fit_temperature(raw, outcomes)
    after = calibration.scale(raw, temperature)
    assert temperature > 1
    assert after[0, 2] == pytest.approx(0.60, abs=1e-4)
    np.testing.assert_array_equal(raw.argmax(axis=1), after.argmax(axis=1))
    np.testing.assert_allclose(after.sum(axis=1), 1)
    assert (after[:, 1] == 0).all()


def test_reliability_counts_ties_as_a_failed_arrow():
    raw = np.array([[0.20, 0.10, 0.70], [0.30, 0.0, 0.70], [0.70, 0.10, 0.20]])
    buckets = calibration.reliability(raw, np.array([2, 1, 2]))
    bucket = next(row for row in buckets if row["from"] == 0.70)
    assert bucket["count"] == 3 and bucket["wins"] == 1
    assert bucket["average_confidence"] == pytest.approx(0.70)


def test_holdout_outcomes_cannot_change_temperature(monkeypatch):
    index = 1_800_000_000_000 + np.arange(1500) * MINUTE
    features = pd.DataFrame({"label": np.where(np.arange(len(index)) % 3 == 0, -1, 1)}, index=index)
    monkeypatch.setattr(calibration, "_train", lambda _frame, _kind: {})
    monkeypatch.setattr(calibration, "probabilities", lambda _model, frame: np.tile([0.10, 0.0, 0.90], (len(frame), 1)))
    before = calibration.calibration_study(features, Rules())
    features.loc[index[1200]:, "label"] = -1
    after = calibration.calibration_study(features, Rules())
    assert before["temperature"] == after["temperature"]
    assert before["train"]["last_ms"] + DURATION < before["calibration"]["first_ms"]
    assert before["calibration"]["last_ms"] + DURATION < before["holdout"]["first_ms"]
    assert before["after"]["log_loss"] != after["after"]["log_loss"]
