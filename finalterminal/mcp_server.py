"""MCP server: Final Terminal's data for Claude and other MCP agents.

    python -m finalterminal mcp          (stdio transport)

Reads only the Parquet lake (`lake/`), in a DuckDB session sandboxed to that
folder, so it never locks the terminal's databases and cannot touch any other
file. Every tool is read-only.
"""
from __future__ import annotations

import re

import duckdb
try:                                    # mcp 2.x
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:                     # mcp 1.x
    from mcp.server.fastmcp import FastMCP

from . import agents

mcp = FastMCP(
    "final-terminal",
    instructions=(
        "Commodity market data from Meridian, WSI Resources' terminal (formerly Final Terminal; Scott's terminal, the successor "
        "to PTV3/COMMODEX): forward curves for coal (API2, API4, NEWC, Richards Bay), "
        "Brent, WTI, TTF, JKM, Henry Hub, metals and grains back to 1959; board polls "
        "every 5 minutes (intraday); EU gas storage; the Rhine at Kaub; customs trade "
        "flows (supply & demand); commodity news. Prices are each day's OPEN (the "
        "settlement published the evening before); maturity_rank 0 = Spot = the first "
        "listed contract. Intraday timestamps are UTC. Start with data_status or "
        "list_instruments; use query for anything the other tools don't cover."),
)

_db: duckdb.DuckDBPyConnection | None = None
MAX_ROWS = 5000


def db() -> duckdb.DuckDBPyConnection:
    global _db
    if _db is None:
        _db = agents.connect(sandbox=True)
    return _db.cursor()


def _limit(max_rows: int) -> int:
    return max(1, min(int(max_rows), MAX_ROWS))


def _out(df, max_rows: int = 500, latest: bool = False) -> str:
    """`latest` keeps the end of the table: for series in date order."""
    max_rows = _limit(max_rows)
    note = ""
    if len(df) > max_rows:
        which = "latest" if latest else "first"
        note = f"\n[{len(df)} rows; showing the {which} {max_rows} - narrow the query or raise max_rows]"
        df = df.tail(max_rows) if latest else df.head(max_rows)
    if df.empty:
        return "(no rows)"
    return df.to_csv(index=False, float_format="%.6g") + note


@mcp.tool()
def data_status() -> str:
    """When the data was last published and what it covers (instruments, dates, intraday range)."""
    import json
    return json.dumps(agents.status(), indent=1)


@mcp.tool()
def list_instruments(asset_class: str | None = None) -> str:
    """Every instrument key with name, exchange, unit, currency, asset class and first/last date.
    asset_class: coal, energy, metals, agriculture ... (optional filter)."""
    sql = ("SELECT i.key, i.name, i.exchange, i.currency, i.unit, i.asset_class, i.granularity, "
           "i.source, i.aliases, c.first_date, c.last_date, c.max_tenor "
           "FROM instruments i LEFT JOIN (SELECT instrument, min(date) first_date, max(date) last_date, "
           "max(maturity_rank) max_tenor FROM curves GROUP BY 1) c ON c.instrument = i.key")
    params = []
    if asset_class:
        sql += " WHERE i.asset_class ILIKE ?"; params.append(asset_class)
    return _out(db().execute(sql + " ORDER BY i.asset_class, i.key", params).df(), 200)


@mcp.tool()
def get_curve(instrument: str, date: str | None = None) -> str:
    """The forward curve of an instrument on a date (YYYY-MM-DD, default latest), every tenor
    with the change from the previous day. Aliases work (AFR = API4, RICHARDSBAY = API4)."""
    return _out(agents.curve(instrument, date, db=db()), 400)


@mcp.tool()
def get_history(instrument: str, tenor: int = 0, start: str | None = None,
                end: str | None = None, max_rows: int = 2000) -> str:
    """Daily history of one tenor (0 = Spot/front, 1 = Month+1 ...) with day-on-day change.
    Dates YYYY-MM-DD. Past max_rows, the most recent days are kept."""
    df = agents.history(instrument, tenor, start, db=db())
    if end:
        df = df[df["date"] <= end]
    return _out(df, max_rows, latest=True)


@mcp.tool()
def daily_changes(date: str | None = None, tenor: int = 0) -> str:
    """Day-on-day change of every instrument at one tenor (default Spot), on a date
    (default: each instrument's latest day). tenor=-1 returns every tenor."""
    return _out(agents.changes(date, None if tenor < 0 else tenor, db=db()), 3000)


@mcp.tool()
def get_intraday(instrument: str, day: str | None = None, contract_rank: int = 0) -> str:
    """Every board poll of a UTC day (default the latest) for one contract of an instrument
    (contract_rank 0 = front month): last, change vs previous settlement, high, low."""
    return _out(agents.intraday(instrument, day, contract_rank, db=db()), 1000)


@mcp.tool()
def latest_quotes(instrument: str) -> str:
    """The latest poll of an instrument's whole board, contract by contract."""
    inst = agents._resolve(instrument)
    return _out(db().execute(
        "SELECT scraped_at, symbol, month, contract_month, last, change, chg_pct, high, low, time "
        "FROM latest_quotes WHERE instrument = ? ORDER BY contract_month NULLS LAST, contract_key",
        [inst]).df(), 400)


@mcp.tool()
def gas_storage(region: str = "EU", days: int = 60) -> str:
    """European gas storage (GIE AGSI+): EU or a country code (DE, FR, IT, NL, AT ...).
    Fields include full (% full), gas_in_storage (TWh), injection, withdrawal, trend."""
    return _out(agents.gas_storage(region, days, db=db()).reset_index(), 2000)


@mcp.tool()
def trade_flows(dataset: str = "coal", reporter: str | None = None, flow: str = "imports",
                freq: str = "M", partner: str | None = None, start: str | None = None,
                max_rows: int = 1000) -> str:
    """Supply & demand customs trade flows. dataset: coal, lng, metcoke, petcoke.
    flow: imports | exports. freq: M | Y. reporter/partner are country names.
    Without a reporter, lists the reporters available."""
    if not reporter:
        return _out(db().execute(
            "SELECT reporter, min(period) first, max(period) last, count(*) n FROM trade_flows "
            "WHERE dataset = ? AND flow = ? AND freq = ? GROUP BY 1 ORDER BY 1",
            [dataset, flow, freq]).df(), 500)
    sql = ("SELECT period, reporter, partner, product, value FROM trade_flows "
           "WHERE dataset = ? AND flow = ? AND freq = ? AND reporter ILIKE ?")
    params = [dataset, flow, freq, reporter]
    if partner:
        sql += " AND partner ILIKE ?"; params.append(partner)
    if start:
        sql += " AND period >= ?"; params.append(start)
    return _out(db().execute(sql + " ORDER BY period, partner, product", params).df(), max_rows, latest=True)


@mcp.tool()
def search_news(text: str | None = None, topic: str | None = None, days: int = 7,
                limit: int = 50) -> str:
    """Commodity headlines, newest first. topic: Coal, Oil, Gas & LNG, Power & carbon, Metals,
    Precious, Agriculture, Shipping, Mining, Macro, China, Geopolitics."""
    try:
        return _out(agents.news(text, topic, days, limit, db=db()), limit)
    except ValueError as exc:               # an unknown topic, with the list of them
        return str(exc)


_READONLY = re.compile(r"^\s*(select|with|describe|show|summarize|from|pivot|unpivot)\b", re.I)


@mcp.tool()
def query(sql: str, max_rows: int = 500) -> str:
    """Run one read-only SQL query (DuckDB dialect) over the views: curves, spot, daily_changes,
    latest_curve_changes, ohlc, daily_opens, intraday, latest_quotes, yahoo_fronts, fundamentals,
    gas_storage, rhine_kaub, reference_levels, trade_flows, news, equity_bars, instruments."""
    if not _READONLY.match(sql) or ";" in sql.strip().rstrip(";"):
        return "Only a single SELECT / WITH / DESCRIBE / SHOW / SUMMARIZE statement is allowed."
    try:
        # One row past the limit is enough to know there are more: the whole
        # intraday table took 5 GB to load.
        limit = _limit(max_rows)
        df = db().sql(sql.strip().rstrip(";")).limit(limit + 1).df()
        more = len(df) > limit
        return _out(df.head(limit), limit) + (
            f"\n[more rows; showing the first {limit} - narrow the query or raise max_rows]" if more else "")
    except duckdb.Error as exc:
        return f"SQL error: {exc}"


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
