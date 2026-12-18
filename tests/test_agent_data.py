"""What agents and the app read: the lake, the market histories, the MCP
tools and the curve files. One check per fault found on 2026-12-18.

    python tests/test_agent_data.py
"""
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import duckdb
import pandas as pd

from finalterminal import collector, markets, mcp_server
from finalterminal.core.holidays import holiday
from finalterminal.data import boards, curve_files, lake
from finalterminal.data.store import Store
from finalterminal.equities.store import EquityStore

PASS, FAIL = [], []


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}" + (f"   {detail}" if detail else ""))


TMP = Path(tempfile.mkdtemp(prefix="meridian_agents_"))

print("\nWEI / CMDTY histories")


def bars(symbol, days, close=100.0):
    return pd.DataFrame({"symbol": symbol, "date": pd.DatetimeIndex(days), "open": close, "high": close,
                         "low": close, "close": close, "volume": 1.0})


DAYS = pd.bdate_range("2026-01-05", "2026-12-18")
real_download, real_key = markets._download, markets.amber.FRED_API_KEY
from finalterminal.amber import data as amber_data
real_crypto = amber_data.crypto_quotes
amber_data.crypto_quotes = lambda: ("fake", {})
markets.amber.FRED_API_KEY = ""
try:
    def history():
        return markets._read(TMP / "lake/markets/history.parquet").groupby("symbol").size().to_dict()

    markets._download = lambda t, p: pd.concat([bars("CT=F", DAYS), bars("KC=F", DAYS), bars("GC=F", DAYS)])
    markets.update_prices(TMP / "lake", full=True)
    # Yahoo answers the 10-year request with one Cotton bar and no Gold at all.
    markets._download = lambda t, p: pd.concat([bars("CT=F", DAYS[-1:], 105.0), bars("KC=F", DAYS)])
    markets.update_prices(TMP / "lake", full=True)
    got = history()
    check("a 10-year download with one bar, or without a ticker, loses no history",
          got == {"CT=F": len(DAYS), "KC=F": len(DAYS), "GC=F": len(DAYS)}, str(got))
    q = markets._read(TMP / "lake/markets/quotes.parquet").set_index("symbol")
    check("the new bar is still used", q.loc["CT=F", "last"] == 105.0 and round(q.loc["CT=F", "chg_1d"], 6) == 5.0)
    # Crypto trades at weekends: 1W is 7 bars back, 1M 30. Each bar is 1 more.
    every = pd.date_range("2026-01-01", "2026-12-18")
    markets._download = lambda t, p: pd.concat([
        bars("BTC-USD", every).assign(close=[float(i) for i in range(1, len(every) + 1)]),
        bars("KC=F", DAYS).assign(close=[float(i) for i in range(1, len(DAYS) + 1)])])
    markets.update_prices(TMP / "crypto", full=True)
    q = markets._read(TMP / "crypto/markets/quotes.parquet").set_index("symbol")
    n, m = len(every), len(DAYS)
    check("crypto's week and month are 7 and 30 days", abs(q.loc["BTC-USD", "chg_1w"] - 100 * (n / (n - 7) - 1)) < 1e-9
          and abs(q.loc["BTC-USD", "chg_1m"] - 100 * (n / (n - 30) - 1)) < 1e-9)
    check("a future's stay 5 and 21 sessions", abs(q.loc["KC=F", "chg_1w"] - 100 * (m / (m - 5) - 1)) < 1e-9
          and abs(q.loc["KC=F", "chg_1m"] - 100 * (m / (m - 21) - 1)) < 1e-9)
    # A provisional bar that Yahoo withdraws goes.
    markets._download = lambda t, p: bars("KC=F", DAYS.delete(-2))
    markets.update_prices(TMP / "lake", full=True)
    check("a bar Yahoo withdrew in the last days goes", history()["KC=F"] == len(DAYS) - 1)
finally:
    markets._download, markets.amber.FRED_API_KEY = real_download, real_key
    amber_data.crypto_quotes = real_crypto

print("\nEquity bars in the lake")
eq = EquityStore(duckdb.connect(":memory:"))
frame = bars("IBM", DAYS[-3:], 275.02).assign(adj_close=275.02)
eq.upsert_bars(frame)
lake.publish(equities=eq.conn, lake=TMP / "eqlake")
eq.upsert_bars(frame.assign(close=[275.02, 275.02, 283.92]))
lake.publish(equities=eq.conn, lake=TMP / "eqlake")
check("a revised close, same rows and dates, is published",
      duckdb.sql(f"SELECT max(close) FROM '{(TMP / 'eqlake/equities/equity_bars.parquet').as_posix()}'")
      .fetchone()[0] == 283.92)
check("unchanged bars are not written again",
      "equities/equity_bars.parquet" not in lake.publish(equities=eq.conn, lake=TMP / "eqlake").written)

noisy = frame.assign(adj_close=275.02 * (1 + 1e-9), close=[275.02, 275.02, 283.92])
before = eq.conn.execute("SELECT rowid, * FROM equity_bars ORDER BY date").fetchall()
eq.upsert_bars(noisy)
check("bars already stored are not rewritten (the file stops growing)",
      eq.conn.execute("SELECT rowid, * FROM equity_bars ORDER BY date").fetchall() == before)
more = bars("IBM", DAYS[-1:] + pd.Timedelta(days=3), 280.0).assign(adj_close=280.0)
check("a new bar is added", eq.upsert_bars(pd.concat([noisy, more])) == 1 and eq.count("equity_bars") == 4)

print("\nMCP tools")
con = duckdb.connect()
con.execute("CREATE VIEW daily_changes AS SELECT 'API4' AS instrument, 0 AS maturity_rank, 'Spot' AS maturity, "
            "(DATE '2000-01-01' + i::INTEGER) AS date, i::DOUBLE AS last, 1.0 AS change, 1.0 AS change_pct "
            "FROM range(3000) t(i)")
mcp_server._db = con
text = mcp_server.get_history("API4")
last_day = str(date(2000, 1, 1) + pd.Timedelta(days=2999).to_pytimedelta())
check("get_history keeps the latest days when there are too many",
      last_day in text and "2000-01-01" not in text and "showing the latest 2000" in text)
check("get_history up to a date ends there",
      mcp_server.get_history("API4", end="2000-01-05").strip().splitlines()[-1].startswith("2000-01-05"))
# A billion rows: only a query that stops at its limit answers at all.
text = mcp_server.query("SELECT i FROM range(1000000000) t(i)", 5)
check("query reads only the rows it returns", text.splitlines()[:6] == ["i", "0", "1", "2", "3", "4"]
      and "more rows" in text, text[-60:].strip())
check("query under the limit carries no note", "more rows" not in mcp_server.query("SELECT 1 AS a", 5))
check("ORDER BY and WITH survive the limit",
      mcp_server.query("WITH x AS (SELECT i FROM range(9) t(i)) SELECT i FROM x ORDER BY i DESC", 2)
      .splitlines()[1:3] == ["8", "7"])
check("DESCRIBE and SUMMARIZE still work",
      all("last" in mcp_server.query(f"{w} daily_changes") for w in ("DESCRIBE", "SUMMARIZE")))
check("an error is reported, not raised", mcp_server.query("SELECT nope FROM daily_changes").startswith("SQL error"))
con.execute("CREATE TABLE news AS SELECT now()::TIMESTAMP AS published_at, now()::TIMESTAMP AS fetched_at, "
            "'src' AS source, title, topics, '' AS link, '' AS summary FROM (VALUES "
            "('lng', ',OIL,GAS,'), ('wheat', ',AGS,'), ('war', ',GEO,'), ('grid', ',POWER,'), ('none', ',')) v(title, topics)")
got = {t: [x.split(",")[2] for x in mcp_server.search_news(topic=t).splitlines()[1:]]
       for t in ("Gas & LNG", "Agriculture", "Geopolitics", "Power & carbon", "gas", "Oil", "Shipping")}
check("every topic name the tool lists finds its stories",
      got == {"Gas & LNG": ["lng"], "Agriculture": ["wheat"], "Geopolitics": ["war"],
              "Power & carbon": ["grid"], "gas": ["lng"], "Oil": ["lng"], "Shipping": []}, str(got))
check("an unknown topic says which exist", "Gas & LNG" in mcp_server.search_news(topic="bananas"))
check("a write is refused", mcp_server.query("DROP VIEW daily_changes").startswith("Only a single"))
mcp_server._db = None

print("\nCurve files")
store = Store(duckdb.connect(":memory:"))


def curve(day, *prices):
    return pd.DataFrame({"date": pd.Timestamp(day), "maturity": ["Spot", "Month+1"][:len(prices)],
                         "maturity_rank": range(len(prices)), "last": prices})


def put(day, *prices):
    store.conn.execute("DELETE FROM curve_history WHERE instrument = 'JKM' AND date = ?", [day])
    store.add_curve_history("JKM", curve(day, *prices), source="esignal_board")


for d, p in (("2026-12-01", 20.0), ("2026-12-17", 21.0), ("2026-12-18", 19.5)):
    put(d, p, p + 1)
files = TMP / "curves"
curve_files.sync(store, "JKM", files)
put("2026-12-18", 20.93, 21.4)                       # the front rolled ...
real_upsert = curve_files.upsert


def locked(*a, **k):
    raise PermissionError("open in Excel")


curve_files.upsert = locked
try:
    result = curve_files.sync(store, "JKM", files, day=date(2026, 12, 18))
finally:
    curve_files.upsert = real_upsert
check("a correction to a file open in Excel is reported as locked", result["locked"])
result = curve_files.sync(store, "JKM", files)       # ... a later poll, nothing new for the day
spot = curve_files.read("JKM", files).query("maturity_rank == 0").set_index("date")["last"]
check("a later poll writes the correction", result["rewritten"] and spot.iloc[-1] == 20.93 and len(spot) == 3,
      str(spot.tolist()))
check("and then leaves the file alone", not curve_files.sync(store, "JKM", files)["written"])
put("2026-12-01", 20.5, 21.5)
check("an older day is rewritten when named",
      curve_files.sync(store, "JKM", files, day=date(2026, 12, 1))["rewritten"]
      and curve_files.read("JKM", files)["last"].iloc[0] == 20.5)

put("2026-12-17", 21.0, 22.0)
curve_files.sync(store, "JKM", files)
store.conn.execute("DELETE FROM curve_history WHERE instrument = 'JKM' AND date = '2026-12-17'")
curve_files.sync(store, "JKM", files, day=date(2026, 12, 17))
check("a day taken out of the store leaves the file",
      "2026-12-17" not in curve_files.read("JKM", files)["date"].astype(str).str[:10].tolist())

print("\nExchange holidays")
closed = {k: [d.isoformat() for d in pd.bdate_range("2026-11-20", "2027-01-20").date if holiday(k, d)]
          for k in ("WTI", "TTF", "BRN", "CU", "TIO")}
check("US boards: Thanksgiving, Christmas, New Year, Martin Luther King",
      closed["WTI"] == closed["TTF"] == ["2026-11-26", "2026-12-25", "2027-01-01", "2027-01-18"], str(closed["WTI"]))
check("ICE Europe: Christmas and New Year", closed["BRN"] == ["2026-12-25", "2027-01-01"])
check("LME: and Boxing Day, on the Monday", closed["CU"] == ["2026-12-25", "2026-12-28", "2027-01-01"])
check("SGX trades Christmas", closed["TIO"] == ["2027-01-01"])
check("Good Friday follows Easter", holiday("BRN", date(2027, 3, 26)) == "Good Friday"
      and not holiday("BRN", date(2027, 3, 25)))


def poll(day, hour=9):
    at = datetime(2026, 12, day, hour)
    board = pd.DataFrame({"description": "T", "symbol": ["T F27", "T G27"], "month": ["Jan'27", "Feb'27"],
                          "last": [60.0, 61.0], "change": [None, None], "chg_pct": None, "open": None,
                          "high": None, "low": None, "time": "13:00:00"})
    store.add_quotes("WTI", board, source="esignal", scraped_at=at)
    return boards.record_opens(store, "WTI", at)


shut, open_ = poll(25), poll(24)
check("nothing is recorded on Christmas Day", not shut.recorded and "Christmas" in shut.reason, shut.reason)
check("the day before is", open_.recorded == 2, str(open_))

print("\nThe collector's light")
now = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
ago = lambda m: (now - timedelta(minutes=m)).isoformat()
check("an update running for 3 minutes is fine",
      not collector.stuck_since({"status": "updating", "cycle_started": ago(3)}, now))
check("one running for 16 is stuck",
      collector.stuck_since({"status": "updating", "cycle_started": ago(16)}, now) == ago(16))
check("idle until the next update is fine, however long ago the last began",
      not collector.stuck_since({"status": "idle", "cycle_started": ago(40), "next_cycle": ago(-2)}, now))
check("an update 20 minutes overdue is stuck", bool(collector.stuck_since({"status": "idle", "next_cycle": ago(20)}, now)))
check("no state yet is not stuck", collector.stuck_since({}, now) is None)

print("\n" + "=" * 60)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
for name in FAIL:
    print("  FAILED:", name)
sys.exit(1 if FAIL else 0)
