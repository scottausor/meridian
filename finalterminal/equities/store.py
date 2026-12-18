"""DuckDB cache for the equities section.

Deliberately its own file - `data/equities.duckdb` - rather than extra
tables inside `commodex.duckdb`. Two reasons:

  * The commodity store is left exactly as it is. Nothing here can
    migrate, lock or corrupt it.
  * DuckDB allows a single read-write process per file. Keeping the two
    apart means `commodex eq refresh` still runs while the desktop app
    holds the commodity store open, and vice versa.

Three tables, mirroring the three shapes Yahoo returns:

  `equity_bars`    daily (or intraday) OHLCV, keyed on symbol+date so a
                   re-fetch of an overlapping window updates in place
                   instead of duplicating.
  `equity_quotes`  point-in-time snapshots including bid and offer. Every
                   refresh appends, so intraday history accumulates.
  `equity_profile` one row per symbol holding the whole Yahoo payload as
                   JSON text, because the fields differ by asset type and
                   change without notice - storing the dict whole means
                   a new field never needs a schema migration.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pandas as pd

from ..core.config import DATA_DIR
from .provider import BAR_COLUMNS, QUOTE_COLUMNS

EQUITIES_DB_PATH = DATA_DIR / "equities.duckdb"

SCHEMA = """
CREATE TABLE IF NOT EXISTS equity_bars (
    symbol    VARCHAR NOT NULL,
    date      TIMESTAMP NOT NULL,
    interval  VARCHAR NOT NULL DEFAULT '1d',
    open      DOUBLE,
    high      DOUBLE,
    low       DOUBLE,
    close     DOUBLE,
    adj_close DOUBLE,
    volume    DOUBLE,
    PRIMARY KEY (symbol, date, interval)
);

CREATE TABLE IF NOT EXISTS equity_quotes (
    symbol              VARCHAR NOT NULL,
    quote_time          TIMESTAMP NOT NULL,
    last                DOUBLE,
    previous_close      DOUBLE,
    change              DOUBLE,
    change_pct          DOUBLE,
    open                DOUBLE,
    day_high            DOUBLE,
    day_low             DOUBLE,
    bid                 DOUBLE,
    ask                 DOUBLE,
    bid_size            DOUBLE,
    ask_size            DOUBLE,
    volume              DOUBLE,
    avg_volume          DOUBLE,
    market_cap          DOUBLE,
    year_high           DOUBLE,
    year_low            DOUBLE,
    fifty_day_avg       DOUBLE,
    two_hundred_day_avg DOUBLE,
    currency            VARCHAR,
    exchange            VARCHAR,
    quote_type          VARCHAR,
    market_state        VARCHAR,
    source              VARCHAR,
    error               VARCHAR,
    PRIMARY KEY (symbol, quote_time)
);

CREATE TABLE IF NOT EXISTS equity_profile (
    symbol     VARCHAR NOT NULL PRIMARY KEY,
    fetched_at TIMESTAMP,
    name       VARCHAR,
    payload    VARCHAR
);
"""

# quote_time is the key, so it is written first and not repeated.
_QUOTE_TABLE_COLUMNS = ["symbol", "quote_time"] + [
    c for c in QUOTE_COLUMNS if c not in ("symbol", "quote_time")
]


def _naive_utc(values, fill: pd.Timestamp | None = None) -> pd.Series:
    """Coerce a column to naive UTC datetimes, whatever shape it arrives in.

    `utc=True` is what makes this total: without it, a column that is all
    None parses to a naive datetime column which then turns into `object`
    the moment it is filled with a timezone-aware value - and an object
    column has no `.dt`, so the next line raises. That is not theoretical:
    a refresh where every symbol fails produces exactly that column, and
    under pandas 3 it took the whole write down with it.
    """
    stamps = pd.to_datetime(values, errors="coerce", utc=True)
    stamps = pd.Series(stamps).dt.tz_localize(None)
    if fill is not None:
        stamps = stamps.fillna(fill)
    return stamps


class EquityStore:
    """Thin typed wrapper over the equities DuckDB connection."""

    def __init__(self, conn: duckdb.DuckDBPyConnection, read_only: bool = False):
        self.conn = conn
        # DDL is not allowed on a read-only connection, and is not needed
        # there either: `open_equity_store` guarantees the schema exists
        # before it ever hands one out.
        if not read_only:
            self.conn.execute(SCHEMA)

    # --- writes ----------------------------------------------------------
    def upsert_bars(self, frame: pd.DataFrame, interval: str = "1d") -> int:
        """Insert or replace bars. Returns the net new row count.

        Overlapping windows are expected - refreshing 1y of history every
        day re-sends 250 bars that are already stored - so the last bar
        of a session is allowed to overwrite the provisional one fetched
        while the market was still open. Bars already stored as they are
        stay untouched: rewriting five years of them every hour had grown
        the file to ten times its data.
        """
        if frame is None or frame.empty:
            return 0

        payload = frame.copy()
        payload["interval"] = interval
        payload["date"] = _naive_utc(payload["date"]).to_numpy()
        for column in BAR_COLUMNS:
            if column not in payload.columns:
                payload[column] = None

        columns = ["symbol", "date", "interval", "open", "high", "low",
                   "close", "adj_close", "volume"]
        payload = payload[columns].dropna(subset=["symbol", "date"])
        payload = payload.drop_duplicates(subset=["symbol", "date", "interval"],
                                          keep="last")
        if payload.empty:
            return 0

        before = self.count("equity_bars")
        self.conn.register("_all_bars", payload)
        payload = self.conn.execute(
            "SELECT i.* FROM _all_bars i LEFT JOIN equity_bars b "
            "  ON b.symbol = i.symbol AND b.date = i.date AND b.interval = i.interval "
            "WHERE b.symbol IS NULL OR " + " OR ".join(
                # Yahoo's adjusted prices differ in the last digits from one
                # download to the next: not a change.
                f"(CAST(b.{c} AS DOUBLE) IS DISTINCT FROM CAST(i.{c} AS DOUBLE) "
                f" AND coalesce(abs(b.{c} - CAST(i.{c} AS DOUBLE)) > 1e-6 * abs(b.{c}), true))"
                for c in ("open", "high", "low", "close", "adj_close", "volume"))).df()
        self.conn.unregister("_all_bars")
        if payload.empty:
            return 0
        self.conn.register("_incoming_bars", payload)
        self.conn.execute(
            "DELETE FROM equity_bars USING _incoming_bars i "
            "WHERE equity_bars.symbol = i.symbol AND equity_bars.date = i.date "
            "  AND equity_bars.interval = i.interval"
        )
        self.conn.execute("INSERT INTO equity_bars SELECT * FROM _incoming_bars")
        self.conn.unregister("_incoming_bars")
        return self.count("equity_bars") - before

    def add_quotes(self, frame: pd.DataFrame) -> int:
        """Append a snapshot. Rows with no price are still recorded.

        Storing the failures matters: a tile that has been blank for two
        days is a different problem from one that has never been fetched,
        and only the stored `error` column can tell them apart.
        """
        if frame is None or frame.empty:
            return 0

        payload = frame.copy()
        # A row with no timestamp is a failed fetch, and a failed fetch
        # still happened at a time - stamping it now is what lets the
        # dashboard tell "asked and got nothing" from "never asked".
        now = pd.Timestamp(datetime.now(timezone.utc)).tz_localize(None)
        payload["quote_time"] = _naive_utc(payload["quote_time"], fill=now).to_numpy()

        for column in _QUOTE_TABLE_COLUMNS:
            if column not in payload.columns:
                payload[column] = None
        payload = payload[_QUOTE_TABLE_COLUMNS].drop_duplicates(
            subset=["symbol", "quote_time"], keep="last")

        before = self.count("equity_quotes")
        self.conn.register("_incoming_quotes", payload)
        self.conn.execute(
            "INSERT INTO equity_quotes SELECT * FROM _incoming_quotes "
            "ON CONFLICT (symbol, quote_time) DO NOTHING"
        )
        self.conn.unregister("_incoming_quotes")
        return self.count("equity_quotes") - before

    def put_profile(self, symbol: str, payload: dict) -> None:
        if not payload:
            return
        name = (payload.get("longName") or payload.get("shortName")
                or payload.get("displayName") or symbol)
        self.conn.execute("DELETE FROM equity_profile WHERE symbol = ?", [symbol])
        self.conn.execute(
            "INSERT INTO equity_profile VALUES (?, now()::TIMESTAMP, ?, ?)",
            [symbol, name, json.dumps(payload, default=str)],
        )

    # --- reads -----------------------------------------------------------
    def count(self, table: str) -> int:
        return self.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    def symbols(self) -> list[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT symbol FROM equity_bars ORDER BY symbol").fetchall()
        return [r[0] for r in rows]

    def bars(self, symbol: str, interval: str = "1d", start=None, end=None,
             limit: int | None = None) -> pd.DataFrame:
        sql = ["SELECT date, open, high, low, close, adj_close, volume",
               "FROM equity_bars WHERE symbol = ? AND interval = ?"]
        params: list = [symbol, interval]
        if start is not None:
            sql.append("AND date >= ?")
            params.append(pd.Timestamp(start))
        if end is not None:
            sql.append("AND date <= ?")
            params.append(pd.Timestamp(end))
        sql.append("ORDER BY date")
        frame = self.conn.execute(" ".join(sql), params).df()
        if limit and len(frame) > limit:
            frame = frame.tail(limit).reset_index(drop=True)
        return frame

    def latest_quotes(self, symbols: list[str] | None = None) -> pd.DataFrame:
        """The most recent snapshot per symbol."""
        sql = ("SELECT * FROM equity_quotes q WHERE quote_time = ("
               "  SELECT max(quote_time) FROM equity_quotes x "
               "  WHERE x.symbol = q.symbol)")
        params: list = []
        if symbols:
            placeholders = ", ".join("?" for _ in symbols)
            sql += f" AND q.symbol IN ({placeholders})"
            params = list(symbols)
        return self.conn.execute(sql + " ORDER BY symbol", params).df()

    def profile(self, symbol: str) -> dict:
        row = self.conn.execute(
            "SELECT payload, fetched_at FROM equity_profile WHERE symbol = ?",
            [symbol]).fetchone()
        if not row or not row[0]:
            return {}
        try:
            payload = json.loads(row[0])
        except (TypeError, ValueError):
            return {}
        payload["_cached_at"] = str(row[1])
        return payload

    def sparklines(self, symbols: list[str], days: int = 90,
                   interval: str = "1d") -> dict[str, pd.Series]:
        """Closing series per symbol for the dashboard tiles.

        One query for every tile rather than one per tile - at 38 symbols
        the round-trip cost of the naive version is what makes a grid of
        sparklines feel slow.
        """
        if not symbols:
            return {}
        placeholders = ", ".join("?" for _ in symbols)
        frame = self.conn.execute(
            f"SELECT symbol, date, close FROM equity_bars "
            f"WHERE symbol IN ({placeholders}) AND interval = ? "
            f"  AND close IS NOT NULL "
            f"  AND date >= (SELECT max(date) FROM equity_bars) "
            f"      - INTERVAL '{int(days)} days' "
            f"ORDER BY symbol, date",
            [*symbols, interval]).df()
        if frame.empty:
            return {}
        return {symbol: group.set_index("date")["close"]
                for symbol, group in frame.groupby("symbol")}

    def coverage(self) -> pd.DataFrame:
        """Per-symbol summary for the status screen."""
        return self.conn.execute(
            "SELECT symbol, count(*) AS bars, min(date) AS first_date, "
            "       max(date) AS last_date "
            "FROM equity_bars GROUP BY symbol ORDER BY symbol").df()

    def sql(self, query: str, params: list | None = None) -> pd.DataFrame:
        return self.conn.execute(query, params or []).df()

    def close(self) -> None:
        self.conn.close()


class EquityStoreLockedError(RuntimeError):
    """The equities DuckDB file is held by another process."""


def open_equity_store(path: Path | str | None = None,
                      read_only: bool = False) -> EquityStore:
    path = Path(path or EQUITIES_DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # DuckDB refuses to open a database that does not exist yet in
        # read-only mode. An empty cache is the normal state before the
        # first refresh, and `eq status` on a fresh checkout should say
        # "empty", not raise - so the file is created and schema'd once,
        # then reopened with the mode that was asked for.
        if read_only and not path.exists():
            EquityStore(duckdb.connect(str(path))).close()
        return EquityStore(duckdb.connect(str(path), read_only=read_only),
                           read_only=read_only)
    except duckdb.IOException as exc:
        message = str(exc).lower()
        if "another process" in message or "being used" in message:
            raise EquityStoreLockedError(str(exc)) from exc
        raise


@contextmanager
def equity_store_session(path: Path | str | None = None,
                         read_only: bool = False):
    store = open_equity_store(path, read_only=read_only)
    try:
        yield store
    finally:
        store.close()
