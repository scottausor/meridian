"""The historical-workbook pipeline: loader, store sync, migration guard.

Builds small workbooks in the exact layout of the real ones - including
their quirks - in a temp directory, and never opens the real store.

    python tests/test_curve_archive.py
"""
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import duckdb
import numpy as np
import pandas as pd

from finalterminal.data import migrate
from finalterminal.data.connectors.excel_curves import (
    ExcelCurveConnector, load_future_curve_history)
from finalterminal.data.store import Store

PASS, FAIL = [], []


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}"
          + (f"   {detail}" if detail else ""))


TMP = Path(tempfile.mkdtemp(prefix="commodex_curves_"))


def write_workbook(path, dates, tenors=4, base=100.0, overrides=None,
                   string_tail=0, dup_suffix=False):
    """A workbook in the real layout: labels down column A, dates across row 1.

    `string_tail` writes the last N dates as ISO strings the way the real
    files' appended tail does; `dup_suffix` adds the '... 00:00:00.1'
    duplicate column the real files carry for 2024-03-14.
    """
    labels = ["Spot"] + [f"Month+{i}" for i in range(1, tenors)]
    header = []
    for i, d in enumerate(dates):
        header.append(d.strftime("%Y-%m-%d") if i >= len(dates) - string_tail
                      else datetime(d.year, d.month, d.day))
    grid = np.array([[base + r + c * 0.1 for c in range(len(dates))]
                     for r in range(tenors)], dtype=object)
    for (r, c), value in (overrides or {}).items():
        grid[r, c] = value
    if dup_suffix:
        header.append(dates[0].strftime("%Y-%m-%d") + " 00:00:00.1")
        grid = np.column_stack([grid, grid[:, 0]])
    rows = [["Contract Relative", *header]]
    rows += [[labels[r], *grid[r]] for r in range(tenors)]
    pd.DataFrame(rows).to_excel(path, header=False, index=False)
    return path


def new_store():
    return Store(duckdb.connect(":memory:"))


days = pd.bdate_range("2026-08-03", periods=20)

print("\n=== loader ===")
path = write_workbook(TMP / "Q1.xlsx", days, overrides={
    (3, 5): 0, (3, 6): 0.0, (2, 7): -12.5, (1, 8): None}, string_tail=6,
    dup_suffix=True)
loaded = load_future_curve_history(path)
check("exact zeros are dropped", not (loaded["last"] == 0).any())
check("a negative price is kept", (loaded["last"] == -12.5).any())
check("blank cells are dropped", len(loaded) == 20 * 4 - 3 + 4,
      f"{len(loaded)} rows (80 cells - 2 zeros - 1 blank + 4 duplicate-column)")
check("string-dated tail parses to the right days",
      set(pd.to_datetime(loaded["date"]).dt.normalize()) == set(days))
check("tenor labels map to ranks", sorted(loaded["maturity_rank"].unique()) == [0, 1, 2, 3])

from finalterminal.core.tenor import maturity_rank  # noqa: E402
check("a blank label cell (NaN under pandas 3) does not crash",
      maturity_rank(float("nan")) == 999)
check("labels typed with stray spaces still read",
      (maturity_rank(" Spot "), maturity_rank("Month+3 ")) == (0, 3))
blank_row = TMP / "BlankRow.xlsx"
pd.DataFrame([["Contract Relative", datetime(2026, 9, 1), datetime(2026, 9, 2)],
              ["Spot", 100.0, 101.0], [None, 5.0, 5.0], ["M1", 7.0, 7.0],
              ["Month+1", 102.0, 103.0]]).to_excel(blank_row, header=False, index=False)
rows = load_future_curve_history(blank_row)
check("rows with a blank or unknown label are dropped, not stored as tenor 999",
      sorted(rows["maturity_rank"].unique()) == [0, 1] and len(rows) == 4,
      str(sorted(rows["maturity_rank"].unique())))

print("\n=== store sync ===")
store = new_store()
base = load_future_curve_history(write_workbook(TMP / "A.xlsx", days))

first = store.sync_curve_history("X", base)
check("first load: everything new", first["new"] == 80 and first["stored"] == 0,
      str({k: first[k] for k in ("new", "stored")}))
check("first load stored", store.count("curve_history") == 80)

again = store.sync_curve_history("X", base)
check("identical reload changes nothing",
      (again["new"], again["changed"], again["dropped"]) == (0, 0, 0))
check("identical reload keeps the row count", store.count("curve_history") == 80)

corrected = base.copy()
corrected.loc[(corrected["maturity_rank"] == 0)
              & (pd.to_datetime(corrected["date"]) == days[4]), "last"] = 555.0
stats = store.sync_curve_history("X", corrected)
check("a revised value counts as corrected", stats["changed"] == 1, str(stats["changed"]))
value = store.sql("SELECT last FROM curve_history WHERE instrument='X' "
                  "AND date=? AND maturity_rank=0", [days[4].date()]).iloc[0, 0]
check("the revised value replaces the old one", value == 555.0, str(value))

withdrawn = corrected[~((corrected["maturity_rank"] == 3)
                        & (pd.to_datetime(corrected["date"]) == days[2]))]
stats = store.sync_curve_history("X", withdrawn)
check("a withdrawn point counts as dropped", stats["dropped"] == 1)
check("and is removed", store.count("curve_history") == 79)

# Board-derived points: superseded on or before the archive's last day,
# kept after it.
extended = pd.bdate_range("2026-08-03", periods=22)
board = pd.DataFrame({
    "date": [days[10], days[19], extended[21]],
    "maturity": ["Month+1"] * 3, "maturity_rank": [1, 1, 1],
    "last": [1.0, 2.0, 3.0]})
store.add_curve_history("X", board.iloc[2:], source="esignal_board")  # after
store.conn.execute("DELETE FROM curve_history WHERE instrument='X' AND source='excel_curves' "
                   "AND date=? AND maturity_rank=1", [days[19].date()])
store.add_curve_history("X", board.iloc[1:2], source="esignal_board")  # inside
stats = store.sync_curve_history("X", withdrawn)
check("board points inside the archive's span are superseded",
      stats["superseded"] == 1, str(stats["superseded"]))
kinds = store.sql("SELECT source, count(*) n FROM curve_history "
                  "WHERE instrument='X' GROUP BY source").set_index("source")["n"].to_dict()
check("the archive value wins on a shared day",
      store.sql("SELECT source FROM curve_history WHERE instrument='X' "
                "AND date=? AND maturity_rank=1", [days[19].date()]).iloc[0, 0]
      == "excel_curves")
check("board points after the archive's last day survive",
      kinds.get("esignal_board") == 1, str(kinds))

other = store.sync_curve_history("Y", base)
check("syncing one instrument leaves others alone",
      store.sql("SELECT count(*) FROM curve_history WHERE instrument='X'").iloc[0, 0] == 80
      and other["new"] == 80)


class FailOnInsert:
    """A connection that fails the INSERT half-way through a sync."""
    def __init__(self, conn):
        self._conn = conn
    def execute(self, sql, *args, **kwargs):
        if sql.lstrip().upper().startswith("INSERT"):
            raise RuntimeError("simulated failure")
        return self._conn.execute(sql, *args, **kwargs)
    def __getattr__(self, name):
        return getattr(self._conn, name)


before = store.count("curve_history")
real_conn = store.conn
store.conn = FailOnInsert(real_conn)
try:
    store.sync_curve_history("X", base)
    check("a failed sync raises", False)
except RuntimeError:
    check("a failed sync raises", True)
store.conn = real_conn
check("and rolls back - nothing deleted", store.count("curve_history") == before,
      f"{store.count('curve_history')} vs {before}")

print("\n=== migration guard ===")
reason = migrate.refusal_reason
ok = {"stored": 100, "incoming": 110, "stored_first": days[0].date(),
      "stored_last": days[9].date(), "incoming_first": days[0].date(),
      "incoming_last": days[11].date(), "stored_days": 10, "incoming_days": 12,
      "overlap": 100, "changed": 0, "dropped": 0}
check("an extension is accepted", reason(ok) is None)
check("a first load is accepted", reason({**ok, "stored": 0}) is None)
check("a small correction is accepted", reason({**ok, "changed": 1}) is None)
check("a later start is refused",
      "delete that history" in (reason({**ok, "incoming_first": days[3].date()}) or ""))
check("an earlier end is refused",
      "older copy" in (reason({**ok, "incoming_last": days[5].date()}) or ""))
check("fewer days is refused", reason({**ok, "incoming_days": 9}) is not None)
check("mass value changes are refused",
      "right instrument" in (reason({**ok, "changed": 40}) or ""))
check("mass withdrawal is refused", reason({**ok, "dropped": 30}) is not None)
check("an empty workbook is refused", reason({**ok, "incoming": 0}) is not None)

print("\n=== end to end, including the wrong-file case ===")
folder = TMP / "archive"
folder.mkdir()
year = pd.bdate_range("2025-09-01", "2026-08-24")
write_workbook(folder / "API4FutureCurves.xlsx", year, tenors=6)

migrate.ExcelCurveConnector = lambda: ExcelCurveConnector(folder)
store = new_store()
results = migrate.migrate_curve_archive(store, verbose=False)
check("first migration loads", results["API4"]["refused"] is None
      and store.count("curve_history") == len(year) * 6)

newer = pd.bdate_range("2025-09-01", "2026-09-29")
write_workbook(folder / "API4FutureCurves.xlsx", newer, tenors=6)
results = migrate.migrate_curve_archive(store, verbose=False)
added = results["API4"]["new"]
check("an updated workbook adds the new days",
      added == (len(newer) - len(year)) * 6, f"{added} new")

# What happened today: an old, short export copied over the real one.
stale = pd.bdate_range("2026-01-02", "2026-06-30")
write_workbook(folder / "API4FutureCurves.xlsx", stale, tenors=6)
count = store.count("curve_history")
results = migrate.migrate_curve_archive(store, verbose=False)
check("a stale, shorter file is refused", bool(results["API4"]["refused"]),
      results["API4"]["refused"])
check("and the store keeps its history", store.count("curve_history") == count)

write_workbook(folder / "API4FutureCurves.xlsx", newer, tenors=6, base=300.0)
results = migrate.migrate_curve_archive(store, verbose=False)
check("another instrument's prices under this name are refused",
      "right instrument" in (results["API4"]["refused"] or ""),
      results["API4"]["refused"])

results = migrate.migrate_curve_archive(store, verbose=False, force=True)
check("--force loads it anyway", results["API4"]["refused"] is None
      and results["API4"]["forced"])
report = migrate.verify(store)
check("verify agrees after a load", bool(report["match"].all()))
store.conn.execute("UPDATE curve_history SET last = last + 1 "
                   "WHERE instrument='API4' AND maturity_rank=2 AND date = "
                   "(SELECT max(date) FROM curve_history)")
report = migrate.verify(store)
check("verify catches a wrong value the row count cannot",
      int(report.loc[0, "value_mismatches"]) == 1 and not report.loc[0, "match"],
      str(report.loc[0, "value_mismatches"]))

import contextlib  # noqa: E402
import io  # noqa: E402

write_workbook(folder / "API6FutureCurves.xlsx", year, tenors=3)
captured = io.StringIO()
with contextlib.redirect_stdout(captured):
    results = migrate.migrate_curve_archive(new_store(), verbose=False)
check("a workbook for an undefined instrument is flagged, not silently skipped",
      "API6FutureCurves.xlsx: no instrument 'API6'" in captured.getvalue()
      and "API6" not in results, captured.getvalue().strip().splitlines()[-1])

print("\n" + "=" * 60)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
for name in FAIL:
    print("  FAILED:", name)
sys.exit(1 if FAIL else 0)
