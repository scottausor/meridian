"""The agent lake: Final Terminal's data as plain Parquet files, readable by
any number of programs at any time, with no lock.

Why it exists: a DuckDB database file can be open for writing by one
process only, and on Windows that process locks the file against everyone
else - read-only readers included. That is why agents could not read
PTV3's `commodex.duckdb` while COMMODEX was open. The terminal still keeps
its DuckDB files (it needs a transactional store), but after every poll and
sync it publishes what changed to `lake/` as Parquet, and agents read only
that. A Parquet file is never "held" by its writer: each one is written to a
temporary name and swapped into place, so a reader sees the old file or the
new one, never half of one.

Layout (all under LAKE_DIR):

    curves/<INSTRUMENT>.parquet       every curve point, one row per date x tenor
    ohlc_bars.parquet                 daily OHLC (Yahoo front months)
    daily_opens.parquet               each contract's captured open, by trade date
    intraday/<YYYY-MM-DD>.parquet     every board poll of that UTC day
                                      (one row per poll x contract)
    fundamentals/observations.parquet gas storage (GIE AGSI+), Rhine at Kaub ...
    fundamentals/trade_flows.parquet  supply & demand customs trade flows
    fundamentals/reference_levels.parquet
    news/<YYYY-MM>.parquet            headlines, by month published
    equities/equity_bars.parquet
    instruments.parquet               what every instrument key is
    manifest.json                     what was published when, rows, last dates
    catalog.sql                       CREATE VIEW statements over all of it

`finalterminal.agents.connect()` (Python), the MCP server
(`python -m finalterminal mcp`) and `catalog.sql` (any DuckDB) all read
this folder.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from ..core.config import PROJECT_ROOT

LAKE_DIR = Path(os.environ.get("FINALTERMINAL_LAKE", PROJECT_ROOT / "lake"))
STATE_FILE = "_state.json"
@dataclass
class PublishReport:
    written: dict[str, int] = field(default_factory=dict)   # file -> rows
    skipped: int = 0
    failures: dict[str, str] = field(default_factory=dict)
    seconds: float = 0.0

    def summary(self) -> str:
        s = f"lake: {len(self.written)} files updated, {self.skipped} unchanged"
        if self.failures:
            s += f", {len(self.failures)} failed ({', '.join(self.failures)})"
        return s + f" ({self.seconds:.1f}s)"


# --- writing -----------------------------------------------------------------
def _replace(tmp: Path, dest: Path, attempts: int = 25) -> None:
    """Swap a finished file into place. A reader that has the old file open
    at that instant (or OneDrive uploading it) makes Windows refuse briefly,
    so try again for a few seconds."""
    for i in range(attempts):
        try:
            os.replace(tmp, dest)
            return
        except PermissionError:
            time.sleep(0.2 * (1 + i // 5))
    raise PermissionError(f"{dest.name} stayed in use; new version left as {tmp.name}")


def _write(con: duckdb.DuckDBPyConnection, query: str, dest: Path, params=None) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.stem}.{os.getpid()}.tmp")
    con.execute(f"COPY ({query}) TO '{tmp.as_posix()}' "
                f"(FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 122880)", params or [])
    rows = con.execute(f"SELECT count(*) FROM read_parquet('{tmp.as_posix()}')").fetchone()[0]
    _replace(tmp, dest)
    return rows


def _fingerprint(con, query: str, params=None) -> str:
    row = con.execute(query, params or []).fetchone()
    return "|".join(str(v) for v in row)


def _load_state(lake: Path) -> dict:
    try:
        return json.loads((lake / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(lake: Path, state: dict) -> None:
    tmp = lake / f".{STATE_FILE}.tmp"
    tmp.write_text(json.dumps(state, indent=1, default=str), encoding="utf-8")
    _replace(tmp, lake / STATE_FILE)


class _Publisher:
    def __init__(self, lake: Path, force: bool):
        self.lake = lake
        self.state = {} if force else _load_state(lake)
        self.report = PublishReport()

    def one(self, con, name: str, fingerprint_sql: str, query: str,
            params=None, fp_params=None) -> None:
        """Re-publish `name` only if its fingerprint changed."""
        try:
            fp = _fingerprint(con, fingerprint_sql, fp_params if fp_params is not None else params)
            dest = self.lake / name
            if self.state.get(name) == fp and dest.exists():
                self.report.skipped += 1
                return
            self.report.written[name] = _write(con, query, dest, params)
            self.state[name] = fp
        except Exception as exc:   # one bad dataset never stops the rest
            self.report.failures[name] = f"{type(exc).__name__}: {exc}".splitlines()[0]


# --- what gets published ------------------------------------------------------
def _whole(con, pub: _Publisher, table: str) -> None:
    """A small table, published whole to tables/<table>.parquet."""
    pub.one(con, f"tables/{table}.parquet",
            f'SELECT count(*), coalesce(sum(hash(t::VARCHAR)), 0) FROM "{table}" t',
            f'SELECT * FROM "{table}"')


def publish_market(con, pub: _Publisher) -> None:
    """Curves, OHLC, opens and intraday polls from the main store."""
    insts = [r[0] for r in con.execute(
        "SELECT DISTINCT instrument FROM curve_history ORDER BY 1").fetchall()]
    for inst in insts:
        pub.one(con, f"curves/{inst}.parquet",
                "SELECT count(*), max(date), round(sum(last), 6) FROM curve_history WHERE instrument = ?",
                "SELECT instrument, date, maturity, maturity_rank, last, source "
                "FROM curve_history WHERE instrument = ? ORDER BY date, maturity_rank",
                [inst])
    pub.one(con, "ohlc_bars.parquet",
            "SELECT count(*), max(date), round(sum(close), 6) FROM ohlc_bars",
            "SELECT * FROM ohlc_bars ORDER BY instrument, date")
    pub.one(con, "daily_opens.parquet",
            "SELECT count(*), max(captured_at) FROM daily_opens",
            "SELECT * FROM daily_opens ORDER BY instrument, trade_date, contract_month")
    _whole(con, pub, "migration_log")
    pub.one(con, "yahoo_fronts.parquet",
            "SELECT count(*), max(resolved_at) FROM yahoo_fronts",
            "SELECT * FROM yahoo_fronts ORDER BY instrument")
    # Intraday: one file per UTC day. Days already final are written once;
    # the last two are refreshed whenever a poll adds to them.
    days = [r[0] for r in con.execute(
        "SELECT DISTINCT CAST(scraped_at AS DATE) d FROM quotes ORDER BY d").fetchall()]
    for day in days:
        name = f"intraday/{day.isoformat()}.parquet"
        pub.one(con, name,
                "SELECT count(*), max(scraped_at) FROM quotes "
                "WHERE scraped_at >= ? AND scraped_at < CAST(? AS DATE) + 1",
                "SELECT * FROM quotes WHERE scraped_at >= ? AND scraped_at < CAST(? AS DATE) + 1 "
                "ORDER BY instrument, scraped_at, contract_month NULLS LAST, contract_key",
                [day, day])


def publish_fundamentals(con, pub: _Publisher) -> None:
    pub.one(con, "fundamentals/observations.parquet",
            "SELECT count(*), max(updated_at), max(date) FROM observations",
            "SELECT * FROM observations ORDER BY dataset, region, field, date")
    pub.one(con, "fundamentals/trade_flows.parquet",
            "SELECT count(*), max(period), (SELECT max(imported_at) FROM trade_files) FROM trade_flows",
            "SELECT * FROM trade_flows ORDER BY dataset, flow, freq, reporter, partner, period")
    pub.one(con, "fundamentals/reference_levels.parquet",
            "SELECT count(*), max(fetched_at) FROM reference_levels",
            "SELECT * FROM reference_levels")
    for t in ("sync_log", "trade_coverage", "trade_files"):
        _whole(con, pub, t)


def publish_news(con, pub: _Publisher) -> None:
    months = [r[0] for r in con.execute(
        "SELECT DISTINCT strftime(coalesce(published_at, fetched_at), '%Y-%m') m "
        "FROM news_items ORDER BY m").fetchall()]
    for m in months:
        pub.one(con, f"news/{m}.parquet",
                "SELECT count(*), max(fetched_at), count(opened_at) FROM news_items "
                "WHERE strftime(coalesce(published_at, fetched_at), '%Y-%m') = ?",
                "SELECT * FROM news_items WHERE strftime(coalesce(published_at, fetched_at), '%Y-%m') = ? "
                "ORDER BY coalesce(published_at, fetched_at) DESC",
                [m])
    for t in ("news_feeds", "news_meta"):
        _whole(con, pub, t)


def publish_equities(con, pub: _Publisher) -> None:
    pub.one(con, "equities/equity_bars.parquet",
            "SELECT count(*), max(date), round(sum(close), 4), round(sum(adj_close), 4) "
            "FROM equity_bars",
            "SELECT * FROM equity_bars ORDER BY symbol, interval, date")
    for t in ("equity_quotes", "equity_profile"):
        _whole(con, pub, t)


def publish_instruments(pub: _Publisher) -> None:
    import pandas as pd
    from ..core.symbols import INSTRUMENTS
    rows = [{k: v for k, v in asdict(i).items() if k not in ("aliases", "url")}
            | {"aliases": ",".join(i.aliases)} for i in INSTRUMENTS]
    df = pd.DataFrame(rows)  # noqa: F841 - read by the query below
    con = duckdb.connect()
    con.register("df", df)
    pub.one(con, "instruments.parquet", "SELECT md5(string_agg(df::VARCHAR, '' ORDER BY key)) FROM df",
            "SELECT * FROM df ORDER BY key")
    con.close()


# --- catalog -------------------------------------------------------------------
def catalog_sql(lake: Path = LAKE_DIR) -> str:
    """CREATE VIEW statements over the lake, for any DuckDB session."""
    p = lambda rel: (lake / rel).as_posix()  # noqa: E731
    return f"""-- Final Terminal agent catalog. Generated by finalterminal.data.lake.
-- Run in any DuckDB (in-memory is fine): duckdb -init catalog.sql
-- Every view reads Parquet files; nothing here locks anything.

CREATE OR REPLACE VIEW instruments AS SELECT * FROM read_parquet('{p("instruments.parquet")}');

-- Every curve point: instrument x date x tenor. maturity_rank 0 = Spot
-- (the first listed contract), 1 = Month+1 ... Each price is the day's OPEN
-- (the settlement published the evening before), as in PTV3.
CREATE OR REPLACE VIEW curves AS
  SELECT * FROM read_parquet('{p("curves/*.parquet")}', union_by_name = true);

CREATE OR REPLACE VIEW spot AS
  SELECT instrument, date, last AS price, source FROM curves WHERE maturity_rank = 0;

-- Day-on-day change of every curve point.
CREATE OR REPLACE VIEW daily_changes AS
  SELECT instrument, maturity, maturity_rank, date, last,
         lag(date) OVER w AS prev_date,
         lag(last) OVER w AS prev_last,
         last - lag(last) OVER w AS change,
         100 * (last / nullif(lag(last) OVER w, 0) - 1) AS change_pct
  FROM curves
  WINDOW w AS (PARTITION BY instrument, maturity_rank ORDER BY date);

-- The latest day of every instrument's curve against the day before it.
CREATE OR REPLACE VIEW latest_curve_changes AS
  SELECT d.* FROM daily_changes d
  JOIN (SELECT instrument, max(date) AS date FROM curves GROUP BY 1) m USING (instrument, date);

CREATE OR REPLACE VIEW ohlc AS SELECT * FROM read_parquet('{p("ohlc_bars.parquet")}');
CREATE OR REPLACE VIEW daily_opens AS SELECT * FROM read_parquet('{p("daily_opens.parquet")}');
CREATE OR REPLACE VIEW yahoo_fronts AS SELECT * FROM read_parquet('{p("yahoo_fronts.parquet")}');

-- Every board poll (eSignal every 5 minutes, Yahoo front contracts):
-- scraped_at is UTC. change / chg_pct are the board's move against the
-- previous settlement.
CREATE OR REPLACE VIEW intraday AS
  SELECT * FROM read_parquet('{p("intraday/*.parquet")}', union_by_name = true);

-- The most recent poll of each instrument, contract by contract.
CREATE OR REPLACE VIEW latest_quotes AS
  SELECT q.* FROM intraday q
  JOIN (SELECT instrument, max(scraped_at) AS scraped_at FROM intraday GROUP BY 1) m
    USING (instrument, scraped_at);

CREATE OR REPLACE VIEW fundamentals AS
  SELECT * FROM read_parquet('{p("fundamentals/observations.parquet")}');
CREATE OR REPLACE VIEW gas_storage AS
  SELECT region, date, field, value, status FROM fundamentals WHERE dataset = 'gie_storage';
CREATE OR REPLACE VIEW rhine_kaub AS
  SELECT date, field, value, status FROM fundamentals WHERE dataset = 'wsv_level';
CREATE OR REPLACE VIEW reference_levels AS
  SELECT * FROM read_parquet('{p("fundamentals/reference_levels.parquet")}');
-- Supply & demand: customs trade flows (coal, LNG, met coke, petcoke).
CREATE OR REPLACE VIEW trade_flows AS
  SELECT * FROM read_parquet('{p("fundamentals/trade_flows.parquet")}');

CREATE OR REPLACE VIEW news AS
  SELECT * FROM read_parquet('{p("news/*.parquet")}', union_by_name = true);
CREATE OR REPLACE VIEW equity_bars AS
  SELECT * FROM read_parquet('{p("equities/equity_bars.parquet")}');
"""


# --- the app's view of the lake ------------------------------------------------
# Each store's tables, as views with the store's own table names, so the
# terminal's screens (written against DuckDB tables) read the lake unchanged.
APP_TABLES = {
    "main": {"curve_history": "curves/*.parquet", "quotes": "intraday/*.parquet",
             "daily_opens": "daily_opens.parquet", "ohlc_bars": "ohlc_bars.parquet",
             "yahoo_fronts": "yahoo_fronts.parquet", "migration_log": "tables/migration_log.parquet"},
    "fundamentals": {"observations": "fundamentals/observations.parquet",
                     "trade_flows": "fundamentals/trade_flows.parquet",
                     "reference_levels": "fundamentals/reference_levels.parquet",
                     "sync_log": "tables/sync_log.parquet",
                     "trade_coverage": "tables/trade_coverage.parquet",
                     "trade_files": "tables/trade_files.parquet"},
    "news": {"news_items": "news/*.parquet", "news_feeds": "tables/news_feeds.parquet",
             "news_meta": "tables/news_meta.parquet"},
    "equities": {"equity_bars": "equities/equity_bars.parquet",
                 "equity_quotes": "tables/equity_quotes.parquet",
                 "equity_profile": "tables/equity_profile.parquet"},
}


def app_connection(store: str, lake: Path = LAKE_DIR) -> duckdb.DuckDBPyConnection:
    """An in-memory DuckDB whose views carry `store`'s table names, over the lake.

    Read-only by construction: there is nothing to write to. A view whose
    files are not published yet is simply absent."""
    con = duckdb.connect()
    con.execute("SET enable_object_cache = true")
    for table, rel in APP_TABLES[store].items():
        path = (lake / rel).as_posix()
        try:
            con.execute(f"CREATE VIEW \"{table}\" AS SELECT * FROM read_parquet('{path}', union_by_name = true)")
        except duckdb.Error:
            pass
    return con


LIVE_VIEWS = {"quotes"}     # large and growing every poll: read in place, not loaded


def load_app_connection(store: str, lake: Path = LAKE_DIR) -> duckdb.DuckDBPyConnection:
    """Like `app_connection`, but each table loaded into memory (seconds, once
    per publish) so the screens' many small queries do not each re-read files.
    `quotes` stays a view over the day files."""
    con = duckdb.connect()
    for table, rel in APP_TABLES[store].items():
        path = (lake / rel).as_posix()
        kind = "VIEW" if table in LIVE_VIEWS else "TABLE"
        order = " ORDER BY instrument, maturity_rank, date" if table == "curve_history" else ""
        try:
            con.execute(f"CREATE {kind} \"{table}\" AS SELECT * FROM "
                        f"read_parquet('{path}', union_by_name = true){order}")
        except duckdb.Error:
            if any(lake.glob(rel)):      # there but unreadable; absent = not published yet
                raise
    return con


def lake_version(lake: Path = LAKE_DIR) -> float:
    """Changes whenever the collector publishes (the manifest is rewritten last)."""
    try:
        return (lake / "manifest.json").stat().st_mtime
    except OSError:
        return 0.0


def _write_manifest(lake: Path, report: PublishReport) -> None:
    con = duckdb.connect()
    for stmt in catalog_sql(lake).split(";"):
        if stmt.strip() and "CREATE" in stmt:
            try:
                con.execute(stmt)
            except duckdb.Error:
                pass   # a dataset not published yet
    def q(sql):
        try:
            return con.execute(sql).fetchone()
        except duckdb.Error:
            return None
    curves = q("SELECT count(DISTINCT instrument), count(*), min(date), max(date) FROM curves")
    intra = q("SELECT count(*), min(scraped_at), max(scraped_at) FROM intraday")
    manifest = {
        "published_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "lake": lake.as_posix(),
        "curves": curves and {"instruments": curves[0], "rows": curves[1],
                              "first": str(curves[2]), "last": str(curves[3])},
        "intraday": intra and {"rows": intra[0], "first_utc": str(intra[1]), "last_utc": str(intra[2])},
        "last_publish": {"written": report.written, "failures": report.failures},
    }
    con.close()
    tmp = lake / ".manifest.json.tmp"
    tmp.write_text(json.dumps(manifest, indent=1, default=str), encoding="utf-8")
    _replace(tmp, lake / "manifest.json")


def publish(main=None, fundamentals=None, news=None, equities=None,
            lake: Path = LAKE_DIR, force: bool = False) -> PublishReport:
    """Publish whatever changed. Each argument is an open DuckDB connection
    (or cursor) to that store, or None to skip it."""
    t0 = time.time()
    lake.mkdir(parents=True, exist_ok=True)
    pub = _Publisher(lake, force)
    for fn, con in ((publish_market, main), (publish_fundamentals, fundamentals),
                    (publish_news, news), (publish_equities, equities)):
        if con is not None:
            try:
                fn(con, pub)
            except Exception as exc:
                pub.report.failures[fn.__name__] = f"{type(exc).__name__}: {exc}".splitlines()[0]
    publish_instruments(pub)
    _save_state(lake, pub.state)
    (lake / "catalog.sql").write_text(catalog_sql(lake), encoding="utf-8")
    pub.report.seconds = time.time() - t0
    try:
        _write_manifest(lake, pub.report)
    except Exception as exc:
        pub.report.failures["manifest"] = str(exc).splitlines()[0]
    return pub.report


def publish_from_files(force: bool = False, lake: Path = LAKE_DIR) -> PublishReport:
    """Publish by opening the stores read-only - for the command line, when
    the desktop app (which publishes on its own) is not running."""
    from ..core.config import DATA_DIR
    paths = {"main": DATA_DIR / "finalterminal.duckdb",
             "fundamentals": DATA_DIR / "fundamentals.duckdb",
             "news": DATA_DIR / "news.duckdb",
             "equities": DATA_DIR / "equities.duckdb"}
    cons = {}
    for k, path in paths.items():
        if path.exists():
            cons[k] = duckdb.connect(str(path), read_only=True)
    try:
        return publish(**cons, lake=lake, force=force)
    finally:
        for c in cons.values():
            c.close()
