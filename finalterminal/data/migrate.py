"""Load the legacy assets into DuckDB.

Run with:  python -m finalterminal migrate            (or --force, see below)

Re-run it whenever a workbook in `historical data/` is updated. Each
workbook is the record for its instrument: the store is synced to match
it, so new days are added, revised values replace stale ones, and points
the workbook has withdrawn are removed. Neither source is modified; the
Excel files and `terminal.db` stay exactly as they are.

Because a sync can remove data, it refuses a workbook that looks wrong -
one that would shrink the archive, or rewrite a large share of values
that were already agreed. That is what a stale copy or a mislabelled
file looks like. `--force` loads it anyway.
"""
from __future__ import annotations

import sys

import pandas as pd

from ..core.config import LEGACY_CURVE_DIR, LEGACY_SQLITE
from ..core.symbols import INSTRUMENTS
from .connectors import ExcelCurveConnector, LegacySQLiteConnector
from .store import Store, open_store

# An update corrects individual points; it does not rewrite history. If
# more than this share of already-stored points change value, the file is
# more likely the wrong instrument or an old export than a correction.
MAX_CHANGED_SHARE = 0.01
# Likewise for points the workbook no longer carries. The first sync
# after the zero-placeholder fix withdraws 57 of ~24,000 (0.24%).
MAX_DROPPED_SHARE = 0.01


def refusal_reason(stats: dict, max_changed_share: float = MAX_CHANGED_SHARE) -> str | None:
    """Why a workbook should not be synced, or None if it looks sound.

    `max_changed_share` is wider for a source known to revise history in
    blocks (the World Bank's Pink Sheet - data/worldbank.py)."""
    if not stats["stored"]:
        return None                         # first load: nothing to protect
    if not stats["incoming"]:
        return "workbook has no data"

    first, last = stats["incoming_first"], stats["incoming_last"]
    if first > stats["stored_first"]:
        return (f"starts {first} but the store goes back to "
                f"{stats['stored_first']} - it would delete that history")
    if last < stats["stored_last"]:
        return (f"ends {last} but the store runs to {stats['stored_last']} "
                f"- this looks like an older copy")
    if stats["incoming_days"] < stats["stored_days"]:
        return (f"covers {stats['incoming_days']:,} days against "
                f"{stats['stored_days']:,} already stored")

    dropped_share = stats["dropped"] / stats["stored"]
    if dropped_share > MAX_DROPPED_SHARE:
        return (f"would remove {stats['dropped']:,} stored points "
                f"({dropped_share:.1%})")
    if stats["overlap"]:
        changed_share = stats["changed"] / stats["overlap"]
        if changed_share > max_changed_share:
            return (f"changes {stats['changed']:,} of {stats['overlap']:,} "
                    f"existing values ({changed_share:.1%}) - is this the "
                    f"right instrument's file?")
    return None


def migrate_curve_archive(store: Store, verbose: bool = True,
                          force: bool = False) -> dict[str, dict]:
    """Sync every `<KEY>FutureCurves.xlsx` into `curve_history`.

    Returns {key: stats} for each workbook found; stats carries a
    `refused` reason when a workbook was held back.
    """
    connector = ExcelCurveConnector()
    results: dict[str, dict] = {}

    if not connector.available():
        print(f"  ! curve archive not found at {LEGACY_CURVE_DIR}")
        return results

    for inst in INSTRUMENTS:
        path = connector.path_for(inst.key)
        if not path.exists():
            # Yahoo series get their history from Yahoo, not a workbook;
            # listing all 21 as "skipped" would bury the lines that matter.
            if verbose and inst.source != "yahoo":
                print(f"  - {inst.key}: no workbook, skipped")
            continue

        df = connector.fetch_history(inst.key)
        stats = store.diff_curve_history(inst.key, df)
        reason = refusal_reason(stats)

        if reason and not force:
            stats["refused"] = reason
            results[inst.key] = stats
            store.log_migration("curve_archive", len(df), 0,
                                f"{inst.key} REFUSED: {reason}")
            print(f"  ! {inst.key:<5} NOT LOADED - {reason}")
            print(f"          {path}")
            print("          check the file; re-run with --force to load it anyway")
            continue

        stats = store.sync_curve_history(inst.key, df)
        stats["refused"] = None
        stats["forced"] = bool(reason)
        results[inst.key] = stats
        store.log_migration(
            "curve_archive", len(df), stats["new"],
            f"{inst.key}: {stats['new']} new, {stats['changed']} corrected, "
            f"{stats['dropped']} withdrawn, {stats['superseded']} board superseded"
            + (f", FORCED past: {reason}" if reason else ""))

        if verbose:
            print(f"  + {inst.key:<5} {stats['incoming']:>7,} points | "
                  f"{stats['incoming_first']} to {stats['incoming_last']} | "
                  f"{stats['incoming_days']:,} days")
            print(f"          {stats['new']:,} new, {stats['changed']:,} corrected, "
                  f"{stats['dropped']:,} withdrawn, "
                  f"{stats['superseded']:,} board points superseded"
                  + ("   (FORCED)" if reason else ""))

    # A workbook is only read if its key names an instrument, so a new
    # commodity's file dropped in before its instrument exists would
    # otherwise be ignored without a word.
    known = {connector.path_for(inst.key).name.lower() for inst in INSTRUMENTS}
    orphans = sorted(p.name for p in connector.directory.glob("*FutureCurves.xls*")
                     if p.name.lower() not in known and not p.name.startswith("~$"))
    for name in orphans:
        key = name[: -len("FutureCurves.xlsx")] if name.endswith(".xlsx") else name
        print(f"  ? {name}: no instrument '{key}' in core/symbols.py, so it was "
              f"not read - add the instrument first")
    return results


def migrate_curve_files(store: Store, verbose: bool = True) -> dict[str, int]:
    """Fill `curve_history` from the curve files (`historical data/curves/`).

    Each file holds a board's whole history - Bloomberg's and every
    eSignal day (data/curve_files.py) - so on a new computer this is
    where the history comes from. Only empty slots are filled: on the
    computer that wrote the files it adds nothing.
    """
    from . import curve_files
    from ..core.config import CURVES_DIR
    from ..core.tenor import maturity_label

    added = {}
    if not CURVES_DIR.exists():
        if verbose:
            print(f"  - no curve files at {CURVES_DIR}")
        return added
    known = {inst.key for inst in INSTRUMENTS}
    for path in sorted(CURVES_DIR.glob("*FutureCurves.csv")):
        key = path.name[: -len("FutureCurves.csv")]
        if key not in known:
            print(f"  ? {path.name}: no instrument '{key}', not read")
            continue
        frame = curve_files.read(path)
        frame["maturity"] = frame["maturity_rank"].map(maturity_label)
        added[key] = store.add_curve_history(key, frame, source="curve_file")
        if verbose:
            print(f"  + {key:<6} {frame['date'].nunique():>6,} days, "
                  f"{added[key]:>9,} points not already held")
    if added:
        store.log_migration("curve_files", 0, sum(added.values()),
                            ", ".join(f"{k} +{n}" for k, n in added.items() if n))
    return added


def migrate_legacy_quotes(store: Store, verbose: bool = True) -> int:
    """Copy the old SQLite board snapshots into `quotes`."""
    connector = LegacySQLiteConnector()
    if not connector.available():
        if verbose:
            print(f"  ! legacy database not found at {LEGACY_SQLITE}")
        return 0

    raw = connector.fetch_all()
    if raw.empty:
        return 0

    total_added = 0
    for instrument, group in raw.groupby("instrument"):
        source = group["source"].iloc[0] if "source" in group else "esignal"
        added = store.add_quotes(instrument, group.drop(columns=["id"], errors="ignore"),
                                 source=source)
        total_added += added
        store.log_migration("legacy_quotes", len(group), added, instrument)
        if verbose:
            snaps = group["scraped_at"].nunique()
            print(f"  + {instrument:<5} {len(group):>7,} rows read, {added:>7,} new "
                  f"| {snaps} snapshot(s)")
    return total_added


def verify(store: Store) -> pd.DataFrame:
    """Cross-check DuckDB against the source workbooks row for row.

    The workbooks carry a handful of duplicated date columns - Excel
    appended "2024-03-14 00:00:00.1" alongside the real 2024-03-14, with
    an identical price - so the comparison is made against the source
    *deduplicated to calendar-date granularity*, which is the grain the
    store uses. Collapsed duplicates are reported rather than hidden.
    """
    connector = ExcelCurveConnector()
    checks = []
    for inst in INSTRUMENTS:
        path = connector.path_for(inst.key)
        if not path.exists():
            continue
        source_df = connector.fetch_history(inst.key)
        keyed = source_df.assign(_d=source_df["date"].dt.date)
        unique = keyed.drop_duplicates(subset=["_d", "maturity_rank"])
        collapsed = len(source_df) - len(unique)

        # Only the workbook-sourced rows are comparable: curve_history also
        # holds constant-maturity points derived from live boards, which
        # have no counterpart in the Excel files.
        stored = store.sql(
            "SELECT count(*) AS n, min(date) AS d0, max(date) AS d1, "
            "       count(DISTINCT date) AS obs, max(maturity_rank) AS mx "
            "FROM curve_history WHERE instrument = ? AND source = 'excel_curves'",
            [inst.key]
        ).iloc[0]

        # Counts alone would pass a store holding the right number of
        # wrong prices, so every value is compared as well.
        rows = store.sql(
            "SELECT date, maturity_rank, last FROM curve_history "
            "WHERE instrument = ? AND source = 'excel_curves'", [inst.key])
        rows["_d"] = pd.to_datetime(rows["date"]).dt.date
        joined = unique.merge(rows, on=["_d", "maturity_rank"], how="left",
                              suffixes=("_src", "_db"))
        wrong = int((joined["last_db"].isna()
                     | ((joined["last_src"] - joined["last_db"]).abs() > 1e-9)).sum())

        checks.append({
            "instrument": inst.key,
            "source_rows": len(source_df),
            "dupes_collapsed": collapsed,
            "expected": len(unique),
            "stored_rows": int(stored["n"]),
            "value_mismatches": wrong,
            "match": len(unique) == int(stored["n"]) and wrong == 0,
            "first_date": stored["d0"],
            "last_date": stored["d1"],
            "days": int(stored["obs"]),
            "max_tenor": int(stored["mx"]),
        })
    return pd.DataFrame(checks)


def main(force: bool = False) -> int:
    print("COMMODEX migration")
    print("=" * 72)

    store = open_store()
    try:
        # The curve files first: they are the record (Bloomberg's history
        # and every eSignal day), and the archive may not overwrite them.
        print("\n[1/3] Curve files (historical data/curves) -> curve_history")
        migrate_curve_files(store)

        print("\n[2/3] Historical forward-curve archive -> curve_history")
        results = migrate_curve_archive(store, force=force)
        refused = [key for key, stats in results.items() if stats.get("refused")]

        print("\n[3/3] Legacy SQLite snapshots -> quotes")
        migrate_legacy_quotes(store)

        print("\nVerification")
        report = verify(store)
        if report.empty:
            print("  no sources found to verify")
        else:
            print(report.to_string(index=False))

        print("\nArchive shape (what the analytics can actually rely on)")
        shape = store.sql(
            "WITH d AS ("
            "  SELECT instrument, date, count(*) AS tenors"
            "  FROM curve_history GROUP BY instrument, date)"
            " SELECT instrument,"
            "        min(date) AS spot_from,"
            "        max(date) AS spot_to,"
            "        count(*) AS days,"
            "        min(date) FILTER (WHERE tenors >= 12) AS curves_from,"
            "        count(*) FILTER (WHERE tenors >= 12) AS curve_days,"
            "        max(tenors) AS deepest_curve"
            " FROM d GROUP BY instrument ORDER BY instrument"
        )
        print(shape.to_string(index=False))

        print("\nStore totals")
        print(f"  curve_history : {store.count('curve_history'):>9,} rows")
        print(f"  quotes        : {store.count('quotes'):>9,} rows")

        loaded = report[~report["instrument"].isin(refused)] if not report.empty else report
        ok = loaded.empty or bool(loaded["match"].all())
        print("\n" + ("Every loaded workbook matches the store, value for value."
                      if ok else "MISMATCH - the store differs from a workbook it loaded."))
        if refused:
            print(f"HELD BACK: {', '.join(refused)} - the store still holds the "
                  f"previous data for {'it' if len(refused) == 1 else 'them'}.")
        return 0 if ok and not refused else 1
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main(force="--force" in sys.argv[1:]))
