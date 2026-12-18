"""Open-mode regression tests for the equities store.

The first-run path matters: `eq status` on a fresh checkout opens the
database read-only, and DuckDB refuses to open one that does not exist
yet in that mode.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd

from finalterminal.equities.store import open_equity_store

TMP = Path(__file__).parent / "modes_test.duckdb"
PASS, FAIL = [], []


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}"
          + (f"   {detail}" if detail else ""))


def cleanup():
    for path in (TMP, Path(str(TMP) + ".wal")):
        path.unlink(missing_ok=True)


cleanup()

# 1. read-only against a database that does not exist yet
store = open_equity_store(TMP, read_only=True)
check("read-only creates a missing database", TMP.exists())
check("schema present", store.count("equity_bars") == 0)
check("coverage empty, not raising", store.coverage().empty)
check("latest_quotes empty", store.latest_quotes(["NVDA"]).empty)
check("bars empty", store.bars("NVDA").empty)
check("profile empty", store.profile("NVDA") == {})
check("sparklines empty", store.sparklines(["NVDA"]) == {})
store.close()

# 2. read-write against the now-existing database
store = open_equity_store(TMP)
rows = store.upsert_bars(pd.DataFrame({
    "symbol": ["NVDA"] * 3,
    "date": pd.to_datetime(["2026-09-02", "2026-09-03", "2026-09-04"]),
    "open": [1.0, 2.0, 3.0], "high": [1.0, 2.0, 3.0],
    "low": [1.0, 2.0, 3.0], "close": [1.0, 2.0, 3.0],
    "adj_close": [1.0, 2.0, 3.0], "volume": [10.0, 20.0, 30.0],
}))
check("read-write accepts writes", rows == 3, str(rows))
store.close()

# 3. read-only against an existing database must not attempt DDL
store = open_equity_store(TMP, read_only=True)
check("read-only reads existing rows", store.count("equity_bars") == 3)
check("read-only coverage works", len(store.coverage()) == 1)
try:
    store.upsert_bars(pd.DataFrame({
        "symbol": ["AAPL"], "date": pd.to_datetime(["2026-09-04"]),
        "open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0],
        "adj_close": [1.0], "volume": [1.0]}))
    check("read-only refuses writes", False, "the write succeeded")
except Exception as exc:
    check("read-only refuses writes", True, type(exc).__name__)
store.close()

# 4. thread_copy stays writable and leaves the parent open
store = open_equity_store(TMP)
copy = store.thread_copy()
check("thread copy writes", copy.upsert_bars(pd.DataFrame({
    "symbol": ["AAPL"], "date": pd.to_datetime(["2026-09-04"]),
    "open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0],
    "adj_close": [1.0], "volume": [1.0]})) == 1)
copy.close()
check("parent survives the copy closing", store.count("equity_bars") == 4)
store.close()

cleanup()

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)

