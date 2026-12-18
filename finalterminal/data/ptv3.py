"""Bring Personal Terminal V3's (COMMODEX's) data into Final Terminal.

PTV3 is never written to. Every PTV3 database is opened with
`read_only=True`, every other file is only read, and everything lands in
Final Terminal's own `data/` folder.

Two modes:

  full   - copy each PTV3 DuckDB whole (`COPY FROM DATABASE`) into a temporary
           file, verify every table row for row against the source, and only
           then swap it in. Used once, to take the whole history.
  delta  - add PTV3 rows that Final Terminal does not have yet, table by table,
           on each table's primary key (`INSERT ... ON CONFLICT DO NOTHING`).
           Final Terminal's own rows always win. This is what keeps the two in
           step while PTV3 stays the primary terminal.

Why PTV3's database "denies access" to other programs: DuckDB lets one
process hold a database file for writing, and on Windows that process holds
an exclusive OS lock on the file - so while COMMODEX is open, any other
process, even one asking for read_only, gets "The process cannot access the
file because it is being used by another process". The fix is not to read
PTV3's file at all while it runs: Final Terminal reads it only when it is
free (`is_locked`), and publishes its own data to lock-free Parquet files
for agents (data/lake.py).
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

import duckdb

from ..core.config import DATA_DIR, PROJECT_ROOT

PTV3_ROOT = Path(os.environ.get(
    "PTV3_ROOT", PROJECT_ROOT.parent / "Personal Terminal V3"))
PTV3_DATA = PTV3_ROOT / "data"

# PTV3 file -> Final Terminal file
DATABASES = {
    "commodex.duckdb": "finalterminal.duckdb",
    "fundamentals.duckdb": "fundamentals.duckdb",
    "news.duckdb": "news.duckdb",
    "equities.duckdb": "equities.duckdb",
    "bloomberg/raw.duckdb": "bloomberg/raw.duckdb",
}
# Plain files copied as they are (never rewritten by PTV3 or only rarely).
FILES = {
    "terminal.db": "terminal.db",              # legacy SQLite snapshots
    "chart_drawings.json": "chart_drawings.json",
}


@dataclass
class TableCheck:
    table: str
    source_rows: int
    dest_rows: int
    source_hash: str
    dest_hash: str

    @property
    def ok(self) -> bool:
        return self.source_rows == self.dest_rows and self.source_hash == self.dest_hash


@dataclass
class ImportReport:
    database: str
    mode: str
    added: dict[str, int] = field(default_factory=dict)
    checks: list[TableCheck] = field(default_factory=list)
    error: str | None = None
    seconds: float = 0.0

    @property
    def ok(self) -> bool:
        return self.error is None and all(c.ok for c in self.checks)


def is_locked(path: Path) -> bool:
    """True if another process (COMMODEX) holds the DuckDB file."""
    try:
        con = duckdb.connect(str(path), read_only=True)
    except duckdb.IOException:
        return True
    con.close()
    return False


def _tables(con: duckdb.DuckDBPyConnection, catalog: str) -> list[str]:
    return [r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_catalog = ? AND table_schema = 'main' AND table_type = 'BASE TABLE' "
        "ORDER BY 1", [catalog]).fetchall()]


def _primary_key(con, catalog: str, table: str) -> list[str]:
    row = con.execute(
        "SELECT constraint_column_names FROM duckdb_constraints() "
        "WHERE database_name = ? AND table_name = ? AND constraint_type = 'PRIMARY KEY'",
        [catalog, table]).fetchone()
    return list(row[0]) if row else []


def table_fingerprint(con, catalog: str, table: str) -> tuple[int, str]:
    """Row count and an order-independent checksum of every value in a table."""
    n, h = con.execute(
        f'SELECT count(*), coalesce(sum(hash(t::VARCHAR)), 0)::VARCHAR '
        f'FROM "{catalog}".main."{table}" t').fetchone()
    return int(n), hashlib.sha1(str(h).encode()).hexdigest()[:16]


def verify(con, src: str, dst: str) -> list[TableCheck]:
    checks = []
    for t in _tables(con, src):
        sn, sh = table_fingerprint(con, src, t)
        try:
            dn, dh = table_fingerprint(con, dst, t)
        except duckdb.Error:
            dn, dh = -1, "missing"
        checks.append(TableCheck(t, sn, dn, sh, dh))
    return checks


def full_copy(name: str, ptv3_data: Path = PTV3_DATA, dest_data: Path = DATA_DIR) -> ImportReport:
    """Copy one PTV3 database whole, verified, then swapped into place."""
    report = ImportReport(database=name, mode="full")
    t0 = time.time()
    src_path = ptv3_data / name
    dest_path = dest_data / DATABASES[name]
    tmp_path = dest_path.with_suffix(".importing")
    if not src_path.exists():
        report.error = "not in PTV3"
        return report
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path.unlink(missing_ok=True)
    try:
        con = duckdb.connect()
        con.execute(f"ATTACH '{src_path.as_posix()}' AS src (READ_ONLY)")
        con.execute(f"ATTACH '{tmp_path.as_posix()}' AS dst")
        con.execute("COPY FROM DATABASE src TO dst")
        report.checks = verify(con, "src", "dst")
        con.execute("DETACH dst")
        con.execute("DETACH src")
        con.close()
    except duckdb.IOException as exc:
        report.error = f"locked by another process (is PTV3 open?): {exc}".splitlines()[0]
        tmp_path.unlink(missing_ok=True)
        return report
    if not report.ok:
        report.error = "verification failed - kept the previous copy"
        tmp_path.unlink(missing_ok=True)
        return report
    if dest_path.exists():
        dest_path.replace(dest_path.with_suffix(dest_path.suffix + ".bak"))
    tmp_path.replace(dest_path)
    report.added = {c.table: c.dest_rows for c in report.checks}
    report.seconds = time.time() - t0
    return report


def delta_sync(name: str, ptv3_data: Path = PTV3_DATA, dest_data: Path = DATA_DIR,
               con: duckdb.DuckDBPyConnection | None = None) -> ImportReport:
    """Add PTV3's rows that Final Terminal lacks. Never changes an existing row.

    `con` may be Final Terminal's own open connection to the destination (the
    desktop app passes it, since it already holds that file); otherwise one is
    opened here.
    """
    report = ImportReport(database=name, mode="delta")
    t0 = time.time()
    src_path = ptv3_data / name
    dest_path = dest_data / DATABASES[name]
    if not src_path.exists():
        report.error = "not in PTV3"
        return report
    if not dest_path.exists():
        return full_copy(name, ptv3_data, dest_data)
    own = con is None
    try:
        if own:
            con = duckdb.connect(str(dest_path))
        dst = con.execute("SELECT current_database()").fetchone()[0]
        con.execute(f"ATTACH '{src_path.as_posix()}' AS ptv3_src (READ_ONLY)")
    except duckdb.IOException as exc:
        report.error = f"locked by another process (is PTV3 open?): {exc}".splitlines()[0]
        return report
    try:
        dest_tables = set(_tables(con, dst))
        for t in _tables(con, "ptv3_src"):
            if t not in dest_tables:
                con.execute(f'CREATE TABLE "{dst}".main."{t}" AS FROM ptv3_src.main."{t}"')
                report.added[t] = con.execute(f'SELECT count(*) FROM "{dst}".main."{t}"').fetchone()[0]
                continue
            pk = _primary_key(con, dst, t)
            cols = [r[0] for r in con.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_catalog=? "
                "AND table_name=? ORDER BY ordinal_position", [dst, t]).fetchall()]
            src_cols = {r[0] for r in con.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_catalog='ptv3_src' "
                "AND table_name=?", [t]).fetchall()}
            shared = [c for c in cols if c in src_cols]
            collist = ", ".join(f'"{c}"' for c in shared)
            before = con.execute(f'SELECT count(*) FROM "{dst}".main."{t}"').fetchone()[0]
            if pk:
                con.execute(f'INSERT INTO "{dst}".main."{t}" ({collist}) '
                            f'SELECT {collist} FROM ptv3_src.main."{t}" ON CONFLICT DO NOTHING')
            else:
                # no key (logs): add only rows not already present
                con.execute(f'INSERT INTO "{dst}".main."{t}" ({collist}) '
                            f'SELECT {collist} FROM ptv3_src.main."{t}" '
                            f'EXCEPT SELECT {collist} FROM "{dst}".main."{t}"')
            after = con.execute(f'SELECT count(*) FROM "{dst}".main."{t}"').fetchone()[0]
            report.added[t] = after - before
    except duckdb.Error as exc:
        report.error = str(exc).splitlines()[0]
    finally:
        try:
            con.execute("DETACH ptv3_src")
        except duckdb.Error:
            pass
        if own:
            con.close()
    report.seconds = time.time() - t0
    return report


def copy_files(ptv3_data: Path = PTV3_DATA, dest_data: Path = DATA_DIR) -> dict[str, str]:
    out = {}
    for src_name, dst_name in FILES.items():
        src, dst = ptv3_data / src_name, dest_data / dst_name
        if not src.exists():
            out[src_name] = "absent"
        elif dst.exists():
            out[src_name] = "kept (already here)"
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.suffix == ".db":
                # SQLite: use its backup API so a half-written page is never copied
                with sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True) as s, \
                        sqlite3.connect(dst) as d:
                    s.backup(d)
            else:
                shutil.copy2(src, dst)
            out[src_name] = "copied"
    return out


def run(mode: str = "delta", names: list[str] | None = None) -> list[ImportReport]:
    fn = full_copy if mode == "full" else delta_sync
    return [fn(n) for n in (names or list(DATABASES))]
