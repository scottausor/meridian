"""DuckDB time-series store.

Two tables, matching the two shapes described in `connectors/base.py`:

  `curve_history` - constant-maturity daily curves. ~617k rows migrated
      from the Excel archive. This is what SEAS, roll yield and
      percentile valuation read.
  `quotes`        - dated contract boards, schema-compatible with the
      legacy SQLite `quotes` table so old snapshots migrate straight in.

Both carry natural primary keys so migration is idempotent: re-running it
inserts only genuinely new rows and never duplicates the archive.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import duckdb
import pandas as pd

from ..core.config import DUCKDB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS curve_history (
    instrument    VARCHAR   NOT NULL,
    date          DATE      NOT NULL,
    maturity      VARCHAR   NOT NULL,
    maturity_rank INTEGER   NOT NULL,
    last          DOUBLE,
    source        VARCHAR   NOT NULL,
    PRIMARY KEY (instrument, date, maturity_rank)
);

-- `contract_key` rather than `month` completes the key because the LME
-- copper board leaves the month column as "--" on every row: keying on
-- month would collapse 62 contracts into one. The symbol is the real
-- contract identifier, with month as a fallback.
CREATE TABLE IF NOT EXISTS quotes (
    instrument     VARCHAR   NOT NULL,
    scraped_at     TIMESTAMP NOT NULL,
    contract_key   VARCHAR   NOT NULL,
    symbol         VARCHAR,
    month          VARCHAR,
    contract_month DATE,
    description    VARCHAR,
    last           DOUBLE,
    change         DOUBLE,
    chg_pct        DOUBLE,
    open           DOUBLE,
    high           DOUBLE,
    low            DOUBLE,
    time           VARCHAR,
    source         VARCHAR   NOT NULL,
    PRIMARY KEY (instrument, scraped_at, contract_key)
);

CREATE TABLE IF NOT EXISTS migration_log (
    ran_at     TIMESTAMP,
    task       VARCHAR,
    rows_read  BIGINT,
    rows_added BIGINT,
    detail     VARCHAR
);

-- The price each contract opened a trading day at: last - change from
-- the first board poll inside that day's capture window (see
-- data/boards.py). Keyed on the real contract month, not a tenor rank,
-- so a later poll that fills a contract missing from the first can
-- never collide with it. First capture wins; later ones only cross-check.
CREATE TABLE IF NOT EXISTS daily_opens (
    instrument     VARCHAR   NOT NULL,
    trade_date     DATE      NOT NULL,
    contract_month DATE      NOT NULL,
    symbol         VARCHAR,
    open           DOUBLE    NOT NULL,
    last           DOUBLE,
    change         DOUBLE,
    captured_at    TIMESTAMP NOT NULL,
    PRIMARY KEY (instrument, trade_date, contract_month)
);

-- The actual contract behind each Yahoo continuous ticker (GC=F ->
-- GCZ26.CMX), refreshed by the hourly sync. The 15-minute poll prices
-- this contract directly, so a move is always measured against the same
-- contract's previous settlement - never across a roll.
CREATE TABLE IF NOT EXISTS yahoo_fronts (
    instrument  VARCHAR   NOT NULL PRIMARY KEY,
    ticker      VARCHAR   NOT NULL,
    contract    VARCHAR   NOT NULL,
    resolved_at TIMESTAMP NOT NULL
);

-- Session OHLC bars, for daily candles on HIST. Dated by the session they
-- belong to (the chart convention), unlike curve_history, which files a
-- settlement under the next day it opens. Only sources that publish a high
-- and a low fill it: the Yahoo front months. The eSignal archive is one
-- settlement a day, so its candles are weekly/monthly, built from that.
CREATE TABLE IF NOT EXISTS ohlc_bars (
    instrument VARCHAR NOT NULL,
    date       DATE    NOT NULL,
    open       DOUBLE,
    high       DOUBLE,
    low        DOUBLE,
    close      DOUBLE  NOT NULL,
    source     VARCHAR NOT NULL,
    PRIMARY KEY (instrument, date, source)
);
"""

_CURVE_COLUMNS = ["instrument", "date", "maturity", "maturity_rank", "last", "source"]
# Histories nothing else may overwrite: Bloomberg's settlements, which
# replaced the coal archive's where the two differ (Scott, 2026-10-16:
# "replace with bloomberg values for ICE data, I trust it"), and the
# curve files they were written to (data/curve_files.py), which a new
# computer is rebuilt from. A sync from any other source skips their slots.
PROTECTED_SOURCES = ("bloomberg", "curve_file")
_QUOTE_COLUMNS = ["instrument", "scraped_at", "contract_key", "symbol", "month",
                  "contract_month", "description", "last", "change", "chg_pct",
                  "open", "high", "low", "time", "source"]


class Store:
    """Thin typed wrapper over a DuckDB connection."""

    def __init__(self, conn: duckdb.DuckDBPyConnection, read_only: bool = False):
        self.conn = conn
        self.read_only = read_only
        if not read_only:       # Final Terminal's app reads the lake: no DDL there
            self._upgrade_quotes_schema()
            self.conn.execute(SCHEMA)

    def _upgrade_quotes_schema(self) -> None:
        """Rebuild a pre-`contract_key` quotes table, preserving its rows.

        The original key was (instrument, scraped_at, month). Rather than
        drop the table, the old rows are copied across with contract_key
        derived the same way new ones are.
        """
        tables = {r[0] for r in self.conn.execute(
            "SELECT table_name FROM information_schema.tables").fetchall()}
        if "quotes" not in tables:
            return
        columns = {r[0] for r in self.conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'quotes'").fetchall()}
        if "contract_key" in columns:
            return

        self.conn.execute("ALTER TABLE quotes RENAME TO quotes_v1")
        self.conn.execute(SCHEMA)
        self.conn.execute(
            "INSERT INTO quotes SELECT instrument, scraped_at, "
            "  coalesce(nullif(symbol, ''), nullif(month, ''), '?') AS contract_key, "
            "  symbol, month, contract_month, description, last, change, "
            "  chg_pct, open, high, low, time, source "
            "FROM quotes_v1 ON CONFLICT DO NOTHING"
        )
        self.conn.execute("DROP TABLE quotes_v1")

    # --- writes ---------------------------------------------------------
    def add_curve_history(self, instrument: str, df: pd.DataFrame,
                          source: str = "excel_curves") -> int:
        """Insert constant-maturity rows, skipping ones already stored.

        Returns the number of rows actually added.
        """
        if df.empty:
            return 0
        payload = df.copy()
        payload["instrument"] = instrument
        payload["source"] = source
        payload["date"] = pd.to_datetime(payload["date"]).dt.date
        payload = payload[_CURVE_COLUMNS].drop_duplicates(
            subset=["instrument", "date", "maturity_rank"], keep="last"
        )
        before = self.count("curve_history")
        self.conn.register("_incoming", payload)
        self.conn.execute(
            "INSERT INTO curve_history SELECT * FROM _incoming "
            "ON CONFLICT (instrument, date, maturity_rank) DO NOTHING"
        )
        self.conn.unregister("_incoming")
        return self.count("curve_history") - before

    def _stage_curve(self, instrument: str, df: pd.DataFrame,
                     source: str) -> pd.DataFrame:
        payload = df.copy()
        payload["instrument"] = instrument
        payload["source"] = source
        payload["date"] = pd.to_datetime(payload["date"]).dt.date
        payload = payload[_CURVE_COLUMNS].drop_duplicates(
            subset=["instrument", "date", "maturity_rank"], keep="last"
        )
        if source in PROTECTED_SOURCES or payload.empty:
            return payload
        marks = ", ".join("?" for _ in PROTECTED_SOURCES)
        held = self.conn.execute(
            f"SELECT date, maturity_rank FROM curve_history WHERE instrument = ? "
            f"AND source IN ({marks})", [instrument, *PROTECTED_SOURCES]).df()
        if held.empty:
            return payload
        held["date"] = pd.to_datetime(held["date"]).dt.date
        held["_held"] = True
        merged = payload.merge(held, on=["date", "maturity_rank"], how="left")
        return merged[merged["_held"].isna()][_CURVE_COLUMNS].reset_index(drop=True)

    def diff_curve_history(self, instrument: str, df: pd.DataFrame,
                           source: str = "excel_curves") -> dict:
        """What `sync_curve_history` would change, without changing it.

        `new` are points the store has never held, `changed` are points it
        holds from this source at a different value, `dropped` are points
        this source put there that the incoming data no longer has, and
        `superseded` are the points the sync removes from *other* sources:
        live-board points dated on or before the incoming data's last day,
        and any other point in a slot the incoming data fills.
        """
        payload = self._stage_curve(instrument, df, source)
        self.conn.register("_diff_in", payload)
        try:
            row = self.conn.execute(
                """
                WITH mine AS (SELECT * FROM curve_history
                              WHERE instrument = ? AND source = ?),
                     other AS (SELECT * FROM curve_history
                               WHERE instrument = ? AND source <> ?
                                 AND source NOT IN ('bloomberg', 'curve_file'))
                SELECT
                  (SELECT count(*) FROM _diff_in),
                  (SELECT count(DISTINCT date) FROM _diff_in),
                  (SELECT min(date) FROM _diff_in),
                  (SELECT max(date) FROM _diff_in),
                  (SELECT count(*) FROM mine),
                  (SELECT count(DISTINCT date) FROM mine),
                  (SELECT min(date) FROM mine),
                  (SELECT max(date) FROM mine),
                  (SELECT count(*) FROM _diff_in i JOIN mine m
                     ON m.date = i.date AND m.maturity_rank = i.maturity_rank),
                  (SELECT count(*) FROM _diff_in i JOIN mine m
                     ON m.date = i.date AND m.maturity_rank = i.maturity_rank
                   WHERE abs(i.last - m.last) > 1e-9),
                  (SELECT count(*) FROM mine m WHERE NOT EXISTS (
                     SELECT 1 FROM _diff_in i
                     WHERE i.date = m.date AND i.maturity_rank = m.maturity_rank)),
                  (SELECT count(*) FROM _diff_in i WHERE NOT EXISTS (
                     SELECT 1 FROM curve_history c
                     WHERE c.instrument = i.instrument AND c.date = i.date
                       AND c.maturity_rank = i.maturity_rank)),
                  (SELECT count(*) FROM other o
                   WHERE (o.source = 'esignal_board'
                          AND o.date <= (SELECT max(date) FROM _diff_in))
                      OR EXISTS (SELECT 1 FROM _diff_in i WHERE i.date = o.date
                                 AND i.maturity_rank = o.maturity_rank))
                """,
                [instrument, source, instrument, source],
            ).fetchone()
        finally:
            self.conn.unregister("_diff_in")

        keys = ["incoming", "incoming_days", "incoming_first", "incoming_last",
                "stored", "stored_days", "stored_first", "stored_last",
                "overlap", "changed", "dropped", "new", "superseded"]
        return dict(zip(keys, row))

    def sync_curve_history(self, instrument: str, df: pd.DataFrame,
                           source: str = "excel_curves") -> dict:
        """Make the store hold exactly `df` for this instrument and source.

        Unlike `add_curve_history`, which only ever fills gaps, this lets
        the source correct itself: a revised value replaces the stored
        one, and a point the source has withdrawn is removed.

        The source is also treated as the record for every date up to its
        own last day. Points derived from live boards for those dates are
        removed, since they are intraday snapshots and the archive holds
        the settlement. Board points *after* the archive's last day are
        untouched - they are how the curve stays current between updates.
        Points from other histories (Bloomberg's, data/bloomberg.py) are
        kept, except in a slot the incoming data fills: the archive's own
        points win, the rest of the day stays.

        All of it happens in one transaction, so a failure leaves the
        store exactly as it was. Returns the `diff_curve_history` stats.
        """
        stats = self.diff_curve_history(instrument, df, source)
        payload = self._stage_curve(instrument, df, source)
        if payload.empty:
            return stats

        self.conn.register("_sync_in", payload)
        self.conn.begin()
        try:
            # The source's own points go - except those in days it no
            # longer gets to write (a protected source holds the slot).
            self.conn.execute(
                "DELETE FROM curve_history WHERE instrument = ? AND source = ?",
                [instrument, source])
            self.conn.execute(
                "DELETE FROM curve_history c WHERE instrument = ? AND source <> ? "
                f"AND source NOT IN {PROTECTED_SOURCES!r} AND ("
                "  (source = 'esignal_board' AND date <= (SELECT max(date) FROM _sync_in))"
                "  OR EXISTS (SELECT 1 FROM _sync_in i WHERE i.date = c.date"
                "             AND i.maturity_rank = c.maturity_rank))",
                [instrument, source])
            self.conn.execute("INSERT INTO curve_history SELECT * FROM _sync_in")
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        finally:
            self.conn.unregister("_sync_in")
        return stats

    def add_quotes(self, instrument: str, df: pd.DataFrame, source: str,
                   scraped_at=None) -> int:
        """Insert a board snapshot. `df` uses connector STANDARD_COLUMNS."""
        if df.empty:
            return 0
        from ..core.tenor import parse_esignal_symbol, parse_month

        payload = df.copy()
        payload["instrument"] = instrument
        payload["source"] = source
        if scraped_at is not None:
            payload["scraped_at"] = scraped_at
        payload["scraped_at"] = pd.to_datetime(payload["scraped_at"], format="mixed",
                                               utc=True).dt.tz_localize(None)

        payload["contract_month"] = payload["month"].map(parse_month)
        # LME copper reports month as "--" on every row, so fall back to the
        # contract month encoded in the symbol ("OCD 26U-LME" -> Sep 2026).
        unknown = payload["contract_month"].isna()
        if unknown.any() and "symbol" in payload.columns:
            payload.loc[unknown, "contract_month"] = (
                payload.loc[unknown, "symbol"].map(
                    lambda s: parse_esignal_symbol(s)[1])
            )

        payload["contract_key"] = (
            payload.get("symbol").astype("string")
            .replace("", pd.NA)
            .fillna(payload["month"].astype("string").replace("", pd.NA))
            .fillna("?")
        )
        for col in _QUOTE_COLUMNS:
            if col not in payload.columns:
                payload[col] = None
        payload = payload[_QUOTE_COLUMNS].drop_duplicates(
            subset=["instrument", "scraped_at", "contract_key"], keep="last"
        )
        before = self.count("quotes")
        self.conn.register("_incoming_q", payload)
        self.conn.execute(
            "INSERT INTO quotes SELECT * FROM _incoming_q "
            "ON CONFLICT (instrument, scraped_at, contract_key) DO NOTHING"
        )
        self.conn.unregister("_incoming_q")
        return self.count("quotes") - before

    def derive_curve_history(self, instrument: str | None = None,
                              source: str = "esignal_board") -> int:
        """Turn captured daily opens into constant-maturity curve points.

        A board says "Oct'26 opened at 124.30"; a curve says "Spot =
        124.30". Deriving from `daily_opens` rather than from raw
        snapshots gives board-derived points exactly the meaning the
        historical workbooks have - the price each day opened at - so the
        two can sit in one series without a seam.

        Ranks are by POSITION, the workbooks' convention: 0 ("Spot") is
        the first listed contract, 1 the second, and so on. That was
        checked against the archive, not assumed: on 2026-09-29 the API4
        workbook matched the live board 63/63 by position and 5/62 by
        calendar month. Counting by calendar month, as this method used
        to, runs one month ahead of the archive whenever the current
        month has dropped off the board - late every month.

        Archive points always win: this only fills (instrument, date,
        rank) slots that are empty.
        """
        before = self.count("curve_history")
        where = "WHERE instrument = ?" if instrument else ""
        params = [source] + ([instrument] if instrument else [])
        self.conn.execute(
            f"""
            INSERT INTO curve_history
            SELECT instrument, trade_date,
                   CASE WHEN position = 0 THEN 'Spot'
                        ELSE 'Month+' || CAST(position AS VARCHAR) END,
                   position, open, ? AS source
            FROM (
                SELECT instrument, trade_date, open,
                       CAST(row_number() OVER (
                           PARTITION BY instrument, trade_date
                           ORDER BY contract_month) - 1 AS INTEGER) AS position
                FROM daily_opens {where}
            )
            ON CONFLICT (instrument, date, maturity_rank) DO NOTHING
            """,
            params,
        )
        return self.count("curve_history") - before

    def log_migration(self, task: str, rows_read: int, rows_added: int,
                      detail: str = "") -> None:
        self.conn.execute(
            "INSERT INTO migration_log VALUES (now()::TIMESTAMP, ?, ?, ?, ?)",
            [task, rows_read, rows_added, detail],
        )

    # --- reads ----------------------------------------------------------
    def count(self, table: str) -> int:
        return self.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    def instruments(self) -> list[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT instrument FROM curve_history ORDER BY instrument"
        ).fetchall()
        return [r[0] for r in rows]

    def curve_history(self, instrument: str, max_rank: int | None = None,
                      start=None, end=None) -> pd.DataFrame:
        """All (date, maturity_rank, last) points for an instrument."""
        sql = ["SELECT date, maturity, maturity_rank, last FROM curve_history",
               "WHERE instrument = ?"]
        params: list = [instrument]
        if max_rank is not None:
            sql.append("AND maturity_rank <= ?")
            params.append(max_rank)
        if start is not None:
            sql.append("AND date >= ?")
            params.append(pd.Timestamp(start).date())
        if end is not None:
            sql.append("AND date <= ?")
            params.append(pd.Timestamp(end).date())
        sql.append("ORDER BY date, maturity_rank")
        return self.conn.execute(" ".join(sql), params).df()

    def curve_on(self, instrument: str, date=None) -> pd.DataFrame:
        """The full forward curve on one date (default: latest available)."""
        if date is None:
            return self.conn.execute(
                "SELECT date, maturity, maturity_rank, last FROM curve_history "
                "WHERE instrument = ? AND date = ("
                "  SELECT max(date) FROM curve_history WHERE instrument = ?) "
                "ORDER BY maturity_rank",
                [instrument, instrument],
            ).df()
        return self.conn.execute(
            "SELECT date, maturity, maturity_rank, last FROM curve_history "
            "WHERE instrument = ? AND date = ? ORDER BY maturity_rank",
            [instrument, pd.Timestamp(date).date()],
        ).df()

    def contract_months(self, instrument: str, date) -> pd.DataFrame:
        """(maturity_rank, contract_month) for a board-derived curve on `date`:
        which contract each position was, from the day's captured opens -
        the same ordering `derive_curve_history` ranks by. Empty for a day
        with no captured opens (the coal archive's workbook days)."""
        if date is None:
            return pd.DataFrame(columns=["maturity_rank", "contract_month"])
        return self.conn.execute(
            "SELECT CAST(row_number() OVER (ORDER BY contract_month) - 1 AS INTEGER) "
            "       AS maturity_rank, contract_month "
            "FROM daily_opens WHERE instrument = ? AND trade_date = ? ORDER BY contract_month",
            [instrument, pd.Timestamp(date).date()]).df()

    def replace_ohlc_bars(self, instrument: str, bars: pd.DataFrame, source: str) -> int:
        """Store a source's full bar history for an instrument, replacing it.

        A continuous front-month series is revised as a whole (a missed
        session filled in, a roll re-dated), so it is swapped, not merged.
        The newest bar is left out - during a session it is still live.
        """
        if bars is None or bars.empty:
            return 0
        frame = bars.copy()
        frame["date"] = pd.to_datetime(frame["date"]).dt.normalize()
        frame = (frame.dropna(subset=["close"]).drop_duplicates("date", keep="last")
                 .sort_values("date").iloc[:-1])
        if frame.empty:
            return 0
        for column in ("open", "high", "low"):
            if column not in frame.columns:
                frame[column] = None
        frame["instrument"], frame["source"] = instrument, source
        frame["date"] = frame["date"].dt.date
        payload = frame[["instrument", "date", "open", "high", "low", "close", "source"]]
        self.conn.execute("DELETE FROM ohlc_bars WHERE instrument = ? AND source = ?",
                          [instrument, source])
        self.conn.register("_bars_in", payload)
        try:
            self.conn.execute("INSERT INTO ohlc_bars SELECT * FROM _bars_in")
        finally:
            self.conn.unregister("_bars_in")
        return len(payload)

    def ohlc_bars(self, instrument: str) -> pd.DataFrame:
        return self.conn.execute(
            "SELECT date, open, high, low, close, source FROM ohlc_bars "
            "WHERE instrument = ? ORDER BY date", [instrument]).df()

    def tenor_series(self, instrument: str, rank: int = 0) -> pd.DataFrame:
        """One constant-maturity tenor through time. rank=0 is Spot."""
        return self.conn.execute(
            "SELECT date, last FROM curve_history "
            "WHERE instrument = ? AND maturity_rank = ? AND last IS NOT NULL "
            "ORDER BY date",
            [instrument, rank],
        ).df()

    def latest_board(self, instrument: str) -> pd.DataFrame:
        return self.conn.execute(
            "SELECT * FROM quotes WHERE instrument = ? AND scraped_at = ("
            "  SELECT max(scraped_at) FROM quotes WHERE instrument = ?) "
            "ORDER BY contract_month",
            [instrument, instrument],
        ).df()

    def coverage(self) -> pd.DataFrame:
        """Per-instrument summary shown on the terminal's status screen."""
        return self.conn.execute(
            "SELECT instrument, count(*) AS rows, "
            "       min(date) AS first_date, max(date) AS last_date, "
            "       max(maturity_rank) AS max_tenor, "
            "       count(DISTINCT date) AS observations "
            "FROM curve_history GROUP BY instrument ORDER BY instrument"
        ).df()

    def sql(self, query: str, params: list | None = None) -> pd.DataFrame:
        """Escape hatch for ad-hoc queries (used by the ASK screen)."""
        return self.conn.execute(query, params or []).df()

    def close(self) -> None:
        self.conn.close()


class StoreLockedError(RuntimeError):
    """The DuckDB file is held by another COMMODEX process.

    DuckDB permits a single read-write process at a time, so a running
    desktop app locks out every command-line call. Raised instead of the
    raw IOException so callers can print something actionable.
    """


def open_store(path: Path | str | None = None, read_only: bool = False) -> Store:
    path = Path(path or DUCKDB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        return Store(duckdb.connect(str(path), read_only=read_only))
    except duckdb.IOException as exc:
        message = str(exc).lower()
        if "another process" in message or "being used" in message:
            raise StoreLockedError(str(exc)) from exc
        raise


@contextmanager
def store_session(path: Path | str | None = None, read_only: bool = False):
    store = open_store(path, read_only=read_only)
    try:
        yield store
    finally:
        store.close()


class LakeStore(Store):
    """Final Terminal's app-side store: read-only, over the Parquet lake.

    The terminal never writes from the window any more - the background
    collector does (finalterminal/collector.py). The window loads the lake
    into memory (`lake.load_app_tables`) and answers the screens' hundreds of
    small questions (SPD asks 528) from per-instrument frames cached here,
    instead of one database round trip each. `reset()` drops the cache when
    the collector publishes new data.
    """

    def __init__(self, conn):
        super().__init__(conn, read_only=True)
        self._curves: dict[str, pd.DataFrame] = {}
        self._sql: dict = {}
        self._frames: dict = {}

    def tenor_frame(self, instrument: str, rank: int) -> pd.DataFrame:
        """analytics.spreads' date-indexed frame, converted once and cached."""
        key = (instrument, rank)
        hit = self._frames.get(key)
        if hit is None:
            df = self.tenor_series(instrument, rank)
            if not df.empty:
                df = df.copy()
                df["date"] = pd.to_datetime(df["date"])
                df = df.set_index("date")["last"].rename(instrument).to_frame()
            hit = self._frames[key] = df
        return hit.copy()

    def reset(self, conn=None) -> None:
        if conn is not None:
            self.conn = conn
        self._curves = {}
        self._sql = {}
        self._frames = {}

    def _curve(self, instrument: str) -> pd.DataFrame:
        frame = self._curves.get(instrument)
        if frame is None:
            frame = self.conn.execute(
                "SELECT date, maturity_rank, last FROM curve_history "
                "WHERE instrument = ? AND last IS NOT NULL ORDER BY maturity_rank, date",
                [instrument]).df()
            self._curves[instrument] = frame
        return frame

    def tenor_series(self, instrument: str, rank: int = 0) -> pd.DataFrame:
        frame = self._curve(instrument)
        return frame.loc[frame["maturity_rank"] == rank, ["date", "last"]].reset_index(drop=True)

    def sql(self, query: str, params: list | None = None) -> pd.DataFrame:
        key = (query, tuple(params or []))
        hit = self._sql.get(key)
        if hit is None:
            hit = self._sql[key] = super().sql(query, params)
        return hit.copy()
