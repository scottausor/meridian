"""Read Final Terminal's data from any script, notebook or agent - lock-free.

    from finalterminal.agents import connect
    db = connect()                                  # in-memory DuckDB, views over lake/
    db.sql("SELECT * FROM latest_curve_changes WHERE instrument = 'API2'").df()

or, without importing anything from this project:

    import duckdb
    db = duckdb.connect()
    db.execute(open(r"...\\Final Terminal\\lake\\catalog.sql").read())

Nothing here opens the terminal's DuckDB files, so it works while the
terminal (or PTV3) is running and writing. See AGENTS_DATA.md for the views.
"""
from __future__ import annotations

import json
import os
from datetime import date, timedelta
from pathlib import Path

import duckdb
import pandas as pd

LAKE_DIR = Path(os.environ.get(
    "FINALTERMINAL_LAKE", Path(__file__).resolve().parents[1] / "lake"))


def connect(lake: Path | str = LAKE_DIR, sandbox: bool = False) -> duckdb.DuckDBPyConnection:
    """An in-memory DuckDB with every lake view defined.

    `sandbox=True` (the MCP server uses it) lets the session read the lake
    folder and nothing else on disk or the network, and freezes that setting.
    """
    lake = Path(lake)
    con = duckdb.connect()
    if sandbox:
        con.execute(f"SET allowed_directories = ['{lake.as_posix()}/']")
        con.execute("SET enable_external_access = false")
        con.execute("SET lock_configuration = true")
    sql = (lake / "catalog.sql").read_text(encoding="utf-8")
    for stmt in sql.split(";"):
        if "CREATE" in stmt:
            try:
                con.execute(stmt)
            except duckdb.Error:
                pass   # dataset not published yet
    return con


def status(lake: Path | str = LAKE_DIR) -> dict:
    """The manifest: when the lake was last published, and what it holds."""
    return json.loads((Path(lake) / "manifest.json").read_text(encoding="utf-8"))


def _resolve(key: str) -> str:
    try:
        from .core.symbols import resolve
        inst = resolve(key)
        return inst.key if inst else key.upper()
    except Exception:
        return key.upper()


# --- conveniences ----------------------------------------------------------------
def curve(instrument: str, on: str | date | None = None, db=None) -> pd.DataFrame:
    """The forward curve on a day (default: the latest), with the day-on-day change."""
    db = db or connect()
    inst = _resolve(instrument)
    if on is None:
        on = db.execute("SELECT max(date) FROM curves WHERE instrument = ?", [inst]).fetchone()[0]
    return db.execute(
        "SELECT maturity, maturity_rank, date, last, prev_date, prev_last, change, change_pct "
        "FROM daily_changes WHERE instrument = ? AND date = ? ORDER BY maturity_rank",
        [inst, on]).df()


def history(instrument: str, tenor: int = 0, start: str | date | None = None, db=None) -> pd.DataFrame:
    """One tenor's daily history (tenor 0 = Spot / front)."""
    db = db or connect()
    return db.execute(
        "SELECT date, maturity, last, change, change_pct FROM daily_changes "
        "WHERE instrument = ? AND maturity_rank = ? AND date >= coalesce(?::DATE, DATE '1900-01-01') "
        "ORDER BY date", [_resolve(instrument), tenor, start]).df()


def changes(on: str | date | None = None, tenor: int | None = 0, db=None) -> pd.DataFrame:
    """Every instrument's day-on-day change on a day (default: each one's latest)."""
    db = db or connect()
    view = "latest_curve_changes" if on is None else "daily_changes"
    where, params = [], []
    if on is not None:
        where.append("date = ?"); params.append(on)
    if tenor is not None:
        where.append("maturity_rank = ?"); params.append(tenor)
    sql = f"SELECT * FROM {view}" + (" WHERE " + " AND ".join(where) if where else "")
    return db.execute(sql + " ORDER BY instrument, maturity_rank", params).df()


def intraday(instrument: str, day: str | date | None = None, contract_rank: int = 0, db=None) -> pd.DataFrame:
    """One instrument's polls through a UTC day: the n-th listed contract's
    last / change at each poll (contract_rank 0 = front)."""
    db = db or connect()
    inst = _resolve(instrument)
    day = day or db.execute("SELECT max(scraped_at)::DATE FROM intraday WHERE instrument = ?",
                            [inst]).fetchone()[0]
    return db.execute(
        "WITH q AS (SELECT *, row_number() OVER (PARTITION BY scraped_at "
        "  ORDER BY contract_month NULLS LAST, contract_key) - 1 AS rank "
        "  FROM intraday WHERE instrument = ? AND scraped_at::DATE = ?) "
        "SELECT scraped_at, symbol, month, last, change, chg_pct, high, low, time "
        "FROM q WHERE rank = ? ORDER BY scraped_at", [inst, day, contract_rank]).df()


def gas_storage(region: str = "EU", days: int = 400, db=None) -> pd.DataFrame:
    """GIE AGSI+ storage for a region (EU, DE, FR, IT, NL ...), one column per field."""
    db = db or connect()
    start = date.today() - timedelta(days=days)
    df = db.execute("SELECT date, field, value FROM gas_storage WHERE region = ? AND date >= ?",
                    [region.upper(), start]).df()
    return df.pivot_table(index="date", columns="field", values="value").sort_index()


def news(text: str | None = None, topic: str | None = None, days: int = 7, limit: int = 50,
         db=None) -> pd.DataFrame:
    """Recent headlines, newest first, optionally filtered by text or topic."""
    db = db or connect()
    sql = ("SELECT published_at, source, title, topics, link, summary FROM news "
           "WHERE coalesce(published_at, fetched_at) >= now()::TIMESTAMP - to_days(?)")
    params: list = [days]
    if text:
        sql += " AND (title ILIKE ? OR summary ILIKE ?)"; params += [f"%{text}%"] * 2
    if topic:
        from .news.topics import TOPICS, topic_codes
        codes = topic_codes(topic)          # stored as ",GAS,OIL,"
        if not codes:
            raise ValueError(f"no topic {topic!r}; use one of: " + ", ".join(t.label for t in TOPICS))
        sql += " AND (" + " OR ".join(["topics LIKE ?"] * len(codes)) + ")"
        params += [f"%,{c},%" for c in codes]
    return db.execute(sql + " ORDER BY coalesce(published_at, fetched_at) DESC LIMIT ?",
                      params + [limit]).df()
