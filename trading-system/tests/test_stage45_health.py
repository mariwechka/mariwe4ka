"""Stage 45: health monitor arithmetic and the one-shot E3/E4 runner gate."""
import json

from research.predictive import e34run, health45
from tests.test_predictive_stage43 import _micro_db


def test_health45_forecast_and_alerts():
    assert health45._selfcheck()


def test_reports_mark_short_history_incomplete(tmp_path):
    st = {"research": {}, "backups": {}}
    rows = [{"ts": 10 * health45.DAY - i * 60_000, "load1": 1.0} for i in range(60)]
    out = health45.reports(rows, st, str(tmp_path), 10 * health45.DAY)
    assert out["windows"]["1h"]["complete"] and not out["windows"]["24h"]["complete"]
    assert "error" in out["windows"]["1h"]["lab"]  # no lab database here: reported, not invented


def test_e34run_writes_not_ready_and_never_retrains(tmp_path):
    micro = str(tmp_path / "micro.sqlite3")
    _micro_db(micro, 600).commit()
    out = tmp_path / "e34-result.json"
    e34run.main(str(tmp_path), micro, str(out))
    assert json.loads(out.read_text())["status"] == "not_ready"
    out.write_text(json.dumps({"status": "trained"}))
    e34run.main(str(tmp_path), micro, str(out))
    assert json.loads(out.read_text()) == {"status": "trained"}
