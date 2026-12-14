"""Verify SQLite copies through the research dispatcher (backup directory mounted read-only)."""
from contextlib import closing
from pathlib import Path
import sqlite3

root = Path("/src/deployment/backups")
checks = {
    root / "fixed-time-latest.sqlite3": ("lab_accounts", "lab_bets"),
    max((root / "sqlite").glob("predictive-*.sqlite3")): ("decisions", "ledgers"),
}
for path, tables in checks.items():
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        result = db.execute("PRAGMA integrity_check").fetchall()
        if result != [("ok",)]:
            raise RuntimeError(f"{path.name}: integrity_check failed")
        print(path.name, "integrity_check=ok",
              {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in tables})
