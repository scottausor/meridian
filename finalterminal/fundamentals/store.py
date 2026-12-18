"""DuckDB store for fundamental series - its own file, `data/fundamentals.duckdb`.

Separate from `commodex.duckdb` like the news and equities stores: an
import or a storage sync can never lock or disturb the price data, and
the price-side backups and repairs never have to think about it.

  `observations`  one row per (dataset, region, gas day, field) - long,
                  so a new dataset with different fields needs no new
                  table. `status` is the source's own flag (GIE: C
                  confirmed, E estimated, N no data) and `source` says
                  which route delivered it (the API or a workbook).
  `sync_log`      per (dataset, region): when the API was last asked,
                  when it last answered, and the error if it did not.
  `reference_levels`  fixed marks the source publishes for a series - a
                  river gauge's equivalent low water (GlW), mean water,
                  record low, high-water marks - drawn as lines on charts.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import duckdb
import pandas as pd

from ..core.config import DATA_DIR

FUND_DB_PATH = DATA_DIR / "fundamentals.duckdb"

SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    dataset    VARCHAR NOT NULL,
    region     VARCHAR NOT NULL,
    date       DATE    NOT NULL,
    field      VARCHAR NOT NULL,
    value      DOUBLE,
    status     VARCHAR,
    source     VARCHAR NOT NULL,
    updated_at TIMESTAMP,
    PRIMARY KEY (dataset, region, date, field)
);
CREATE TABLE IF NOT EXISTS sync_log (
    dataset      VARCHAR NOT NULL,
    region       VARCHAR NOT NULL,
    last_attempt TIMESTAMP,
    last_success TIMESTAMP,
    rows         INTEGER,
    error        VARCHAR,
    PRIMARY KEY (dataset, region)
);
-- Supply & demand: customs trade flows (fundamentals/trade.py). Replaced
-- per dataset whenever its workbook in supply-demand/ changes.
CREATE TABLE IF NOT EXISTS trade_flows (
    dataset  VARCHAR NOT NULL,
    flow     VARCHAR NOT NULL,
    freq     VARCHAR NOT NULL,
    reporter VARCHAR NOT NULL,
    partner  VARCHAR NOT NULL,
    product  VARCHAR NOT NULL,
    period   DATE    NOT NULL,
    value    DOUBLE
);
CREATE TABLE IF NOT EXISTS trade_coverage (
    dataset  VARCHAR NOT NULL,
    flow     VARCHAR NOT NULL,
    freq     VARCHAR NOT NULL,
    reporter VARCHAR NOT NULL,
    "first"  DATE,
    "last"   DATE
);
CREATE TABLE IF NOT EXISTS trade_files (
    dataset     VARCHAR PRIMARY KEY,
    path        VARCHAR,
    size        BIGINT,
    mtime       TIMESTAMP,
    imported_at TIMESTAMP,
    rows        BIGINT,
    last_period DATE,
    error       VARCHAR
);
CREATE TABLE IF NOT EXISTS reference_levels (
    dataset    VARCHAR NOT NULL,
    region     VARCHAR NOT NULL,
    code       VARCHAR NOT NULL,
    name       VARCHAR,
    value      DOUBLE,
    unit       VARCHAR,
    note       VARCHAR,
    fetched_at TIMESTAMP,
    PRIMARY KEY (dataset, region, code)
);
"""

META_COLUMNS = ("date", "status", "updated_at")


class FundamentalsStoreLockedError(RuntimeError):
    """fundamentals.duckdb is open for writing in another process."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


class FundamentalsStore:
    def __init__(self, conn: duckdb.DuckDBPyConnection, read_only: bool = False):
        self.conn = conn
        self.read_only = read_only
        if not read_only:
            self.conn.execute(SCHEMA)

    # --- writes -----------------------------------------------------------
    def upsert(self, dataset: str, region: str, frame: pd.DataFrame, source: str,
               protect: tuple[str, ...] = ()) -> int:
        """Store a wide frame (date, status, <field columns>) for one region.

        Revisions replace what was there: GIE re-states recent days for a
        week or two, estimated (E) becoming confirmed (C). Rows already
        delivered by a source named in `protect` are left alone - a
        workbook downloaded last month must not undo the API's revisions.
        Returns the number of values written.
        """
        if frame is None or frame.empty:
            return 0
        fields = [c for c in frame.columns if c not in META_COLUMNS]
        wide = frame.copy()
        wide["date"] = pd.to_datetime(wide["date"]).dt.date
        if "status" not in wide.columns:
            wide["status"] = None
        if "updated_at" not in wide.columns:
            wide["updated_at"] = pd.NaT
        wide["updated_at"] = pd.to_datetime(wide["updated_at"], errors="coerce")
        long = wide.melt(id_vars=list(META_COLUMNS), value_vars=fields,
                         var_name="field", value_name="value")
        long["value"] = pd.to_numeric(long["value"], errors="coerce")
        long = long.dropna(subset=["value"]).drop_duplicates(["date", "field"], keep="last")
        if long.empty:
            return 0
        long["dataset"], long["region"], long["source"] = dataset, region, source
        long["status"] = long["status"].astype("string")
        payload = long[["dataset", "region", "date", "field", "value", "status",
                        "source", "updated_at"]]
        self.conn.register("_obs_in", payload)
        try:
            if protect:
                marks = ", ".join("?" for _ in protect)
                self.conn.execute(
                    "CREATE OR REPLACE TEMP TABLE _obs_keep AS SELECT i.* FROM _obs_in i "
                    "WHERE NOT EXISTS (SELECT 1 FROM observations o WHERE "
                    "o.dataset = i.dataset AND o.region = i.region AND o.date = i.date "
                    f"AND o.field = i.field AND o.source IN ({marks}))", list(protect))
            else:
                self.conn.execute("CREATE OR REPLACE TEMP TABLE _obs_keep AS "
                                  "SELECT * FROM _obs_in")
            written = self.conn.execute("SELECT count(*) FROM _obs_keep").fetchone()[0]
            self.conn.execute("INSERT OR REPLACE INTO observations SELECT * FROM _obs_keep")
            self.conn.execute("DROP TABLE IF EXISTS _obs_keep")
        finally:
            self.conn.unregister("_obs_in")
        return int(written)

    def record_sync(self, dataset: str, region: str, attempted: datetime, ok: bool,
                    rows: int | None = None, error: str | None = None) -> None:
        previous = self.sync_status(dataset).get(region, {})
        self.conn.execute("DELETE FROM sync_log WHERE dataset = ? AND region = ?",
                          [dataset, region])
        self.conn.execute(
            "INSERT INTO sync_log VALUES (?, ?, ?, ?, ?, ?)",
            [dataset, region, attempted,
             attempted if ok else previous.get("last_success"),
             rows if ok else previous.get("rows"),
             None if ok else error])

    def set_references(self, dataset: str, region: str, marks: list[dict]) -> int:
        """Replace a series' reference marks: dicts of code, name, value,
        unit and an optional note (e.g. when a record was set)."""
        if not marks:
            return 0
        self.conn.execute("DELETE FROM reference_levels WHERE dataset = ? AND region = ?",
                          [dataset, region])
        now = utc_now()
        for mark in marks:
            self.conn.execute(
                "INSERT INTO reference_levels VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [dataset, region, mark["code"], mark.get("name"), mark.get("value"),
                 mark.get("unit"), mark.get("note"), now])
        return len(marks)

    # --- reads --------------------------------------------------------------
    def series(self, dataset: str, region: str, field: str) -> pd.DataFrame:
        """(date, last) - named `last` so the price analytics read it as is."""
        return self.conn.execute(
            "SELECT date, value AS last FROM observations "
            "WHERE dataset = ? AND region = ? AND field = ? ORDER BY date",
            [dataset, region, field]).df()

    def frame(self, dataset: str, region: str, start=None) -> pd.DataFrame:
        """Every field for a region, wide: one row per day."""
        sql = ("SELECT date, field, value, status FROM observations "
               "WHERE dataset = ? AND region = ?")
        params: list = [dataset, region]
        if start is not None:
            sql += " AND date >= ?"
            params.append(pd.Timestamp(start).date())
        long = self.conn.execute(sql, params).df()
        if long.empty:
            return pd.DataFrame(columns=["date", "status"])
        wide = long.pivot_table(index="date", columns="field", values="value",
                                aggfunc="last")
        status = long.groupby("date")["status"].last()
        wide.insert(0, "status", status)
        wide = wide.reset_index().sort_values("date")
        wide.columns.name = None
        return wide

    def last_date(self, dataset: str, region: str) -> date | None:
        value = self.conn.execute(
            "SELECT max(date) FROM observations WHERE dataset = ? AND region = ?",
            [dataset, region]).fetchone()[0]
        return value

    def latest_status(self, dataset: str, region: str) -> tuple[date | None, str | None]:
        row = self.conn.execute(
            "SELECT date, status FROM observations WHERE dataset = ? AND region = ? "
            "ORDER BY date DESC LIMIT 1", [dataset, region]).fetchone()
        return (row[0], row[1]) if row else (None, None)

    def references(self, dataset: str, region: str) -> dict[str, dict]:
        frame = self.conn.execute(
            "SELECT code, name, value, unit, note FROM reference_levels "
            "WHERE dataset = ? AND region = ?", [dataset, region]).df()
        return {row.code: {"name": row.name, "value": row.value, "unit": row.unit,
                           "note": row.note if isinstance(row.note, str) else None}
                for row in frame.itertuples(index=False)}

    def latest_reading(self, dataset: str, region: str, field: str):
        """(date, value, updated_at, status) of a field's newest day."""
        row = self.conn.execute(
            "SELECT date, value, updated_at, status FROM observations "
            "WHERE dataset = ? AND region = ? AND field = ? ORDER BY date DESC LIMIT 1",
            [dataset, region, field]).fetchone()
        return row if row else (None, None, None, None)

    def regions(self, dataset: str) -> list[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT region FROM observations WHERE dataset = ? ORDER BY region",
            [dataset]).fetchall()
        return [r[0] for r in rows]

    def coverage(self) -> pd.DataFrame:
        return self.conn.execute(
            "SELECT dataset, region, min(date) AS first_date, max(date) AS last_date, "
            "       count(DISTINCT date) AS days, count(DISTINCT field) AS fields, "
            "       string_agg(DISTINCT source, ',') AS sources "
            "FROM observations GROUP BY dataset, region ORDER BY dataset, region").df()

    def sync_status(self, dataset: str) -> dict[str, dict]:
        frame = self.conn.execute(
            "SELECT region, last_attempt, last_success, rows, error FROM sync_log "
            "WHERE dataset = ?", [dataset]).df()
        out = {}
        for row in frame.itertuples(index=False):
            out[row.region] = {
                "last_attempt": None if pd.isna(row.last_attempt) else row.last_attempt,
                "last_success": None if pd.isna(row.last_success) else row.last_success,
                "rows": None if pd.isna(row.rows) else int(row.rows),
                "error": row.error if isinstance(row.error, str) else None,
            }
        return out

    # --- connection -----------------------------------------------------------
    def thread_copy(self) -> "FundamentalsStore":
        """An independent connection to the same file, for a worker thread."""
        store = FundamentalsStore.__new__(FundamentalsStore)
        store.conn = self.conn.cursor()
        store.read_only = self.read_only
        return store

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass


def open_fundamentals_store(path: Path | str | None = None,
                            read_only: bool = False) -> FundamentalsStore:
    path = Path(path or FUND_DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    if read_only and not path.exists():
        # A read-only connection can't create the schema; make it once.
        open_fundamentals_store(path).close()
    try:
        return FundamentalsStore(duckdb.connect(str(path), read_only=read_only),
                                 read_only=read_only)
    except duckdb.IOException as exc:
        message = str(exc).lower()
        if "another process" in message or "being used" in message or "lock" in message:
            raise FundamentalsStoreLockedError(str(exc)) from exc
        raise
