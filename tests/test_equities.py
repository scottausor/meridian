"""Offline exercise of the equities data layer.

Yahoo is unreachable from this machine, so the provider is replaced with
a fake backend that returns the same shapes the real one does. Everything
downstream - normaliser, store, analytics, service, command parser - is
the real code.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd

from finalterminal.equities import analytics, provider, service, universe
from finalterminal.equities.command import parse_equity
from finalterminal.equities.store import EquityStore
import duckdb

PASS, FAIL = [], []


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    mark = "ok  " if condition else "FAIL"
    print(f"  {mark} {name}" + (f"   {detail}" if detail else ""))


def fake_bars(symbol, n=800, start=100.0, seed=0):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(end=pd.Timestamp("2026-09-04"), periods=n)
    steps = rng.normal(0.0004, 0.018, n)
    close = start * np.exp(np.cumsum(steps))
    return pd.DataFrame({
        "date": dates,
        "open": close * (1 + rng.normal(0, 0.002, n)),
        "high": close * (1 + abs(rng.normal(0, 0.006, n))),
        "low": close * (1 - abs(rng.normal(0, 0.006, n))),
        "close": close,
        "adj_close": close,
        "volume": rng.integers(1e6, 6e7, n).astype(float),
    })


class FakeBackend(provider.Backend):
    """Mimics the real backends, including their failure modes."""
    name = "fake"
    supports_quote_depth = True
    supports_fundamentals = True

    DEAD = {"SPCX"}

    def history(self, symbol, period, interval):
        if symbol in self.DEAD:
            return pd.DataFrame(columns=provider.BAR_COLUMNS)
        n = {"1mo": 22, "3mo": 65, "6mo": 130, "1y": 253, "5y": 800,
             "max": 900}.get(period, 253)
        return provider._normalise_bars(fake_bars(symbol, n, seed=hash(symbol) % 999))

    def quote(self, symbol, deep=False):
        row = provider._empty_quote(symbol, self.name)
        if symbol in self.DEAD:
            row["error"] = "no data returned for this symbol"
            return provider._finish_quote(row)
        bars = self.history(symbol, "1y", "1d")
        row.update({
            "last": float(bars["close"].iloc[-1]),
            "previous_close": float(bars["close"].iloc[-2]),
            "open": float(bars["open"].iloc[-1]),
            "day_high": float(bars["high"].iloc[-1]),
            "day_low": float(bars["low"].iloc[-1]),
            "volume": float(bars["volume"].iloc[-1]),
            "currency": "USD", "exchange": "NMS", "quote_type": "EQUITY",
        })
        if deep:
            last = row["last"]
            row.update({"bid": last - 0.01, "ask": last + 0.01,
                        "bid_size": 300, "ask_size": 200,
                        "market_state": "REGULAR",
                        "market_cap": last * 2.4e9})
        return provider._finish_quote(row)

    def profile(self, symbol):
        return {
            "symbol": symbol, "longName": f"{symbol} Inc",
            "fullExchangeName": "NasdaqGS", "quoteType": "EQUITY",
            "currency": "USD", "sector": "Technology",
            "industry": "Semiconductors", "country": "United States",
            "city": "Santa Clara", "fullTimeEmployees": 29600,
            "website": "https://example.com",
            "marketCap": 3.42e12, "enterpriseValue": 3.39e12,
            "trailingPE": 51.2, "forwardPE": 33.7, "priceToBook": 48.1,
            "profitMargins": 0.5585, "grossMargins": 0.7501,
            "revenueGrowth": 0.6229, "returnOnEquity": 1.093,
            "totalRevenue": 1.65e11, "trailingEps": 3.1,
            "dividendYield": 0.0002, "sharesOutstanding": 2.44e10,
            "recommendationKey": "buy", "numberOfAnalystOpinions": 61,
            "targetMeanPrice": 210.4,
            "longBusinessSummary": "A fake company used to exercise the "
                                   "profile screen without a network.",
        }


print("\n=== 1. universe ===")
check("38 symbols registered", len(universe.UNIVERSE) == 38,
      f"got {len(universe.UNIVERSE)}")
check("9 sections in order", len(universe.sections()) == 9)
check("mag7 complete",
      [e.symbol for e in universe.sections()[0][1]] ==
      ["NVDA", "AAPL", "MSFT", "GOOGL", "AMZN", "META", "TSLA"])
check("caret index preserved", universe.resolve("^GSPC").symbol == "^GSPC")
check("alias resolves", universe.resolve("nikkei").symbol == "^N225")
check("crypto suffix kept", universe.resolve("BTC").symbol == "BTC-USD")
check("strict refuses unknown", universe.resolve("ZZZZ", strict=True) is None)
check("loose invents unknown", universe.resolve("shel").symbol == "shel")
check("kind guessed for unknown", universe.resolve("GC=F").kind == "future")
check("fx 4dp", universe.format_price(18.2431, "fx") == "18.2431")
check("sub-dollar 6dp", universe.format_price(0.5123456, "crypto") == "0.512346")
check("btc 2dp", universe.format_price(109834.2, "crypto") == "109,834.20")
check("yield carries unit", universe.format_price(4.213, "index", "%") == "4.21%")
check("None is dashes", universe.format_price(None) == "--")

print("\n=== 2. bar normaliser ===")
raw = fake_bars("X", 10).set_index("date").drop(columns=["adj_close"])
raw.columns = ["Open", "High", "Low", "Close", "Volume"]
norm = provider._normalise_bars(raw)
check("columns normalised", list(norm.columns) == provider.BAR_COLUMNS)
check("index became date column", norm["date"].notna().all())
check("adj_close filled from close", (norm["adj_close"] == norm["close"]).all())

tz = fake_bars("X", 5)
tz["date"] = pd.to_datetime(tz["date"]).dt.tz_localize("America/New_York")
check("tz-aware dates flattened",
      provider._normalise_bars(tz)["date"].dt.tz is None)

multi = fake_bars("X", 5).set_index("date")[["open", "close"]]
multi.columns = pd.MultiIndex.from_product([["Open", "Close"], ["AAPL"]])
check("multiindex columns collapsed",
      "close" in provider._normalise_bars(multi).columns)

check("empty in, empty out",
      provider._normalise_bars(pd.DataFrame()).empty)

print("\n=== 3. provider batching ===")
prov = provider.YahooProvider(backend=FakeBackend(), workers=6)
symbols = universe.SYMBOLS
quotes, qreport = prov.quote(symbols, deep=True)
check("one row per symbol", len(quotes) == len(symbols))
check("row order preserved", list(quotes["symbol"]) == symbols)
check("dead symbol reported", "SPCX" in qreport.failures)
check("dead symbol still has a row",
      quotes.loc[quotes.symbol == "SPCX", "last"].isna().all())
check("succeeded excludes dead", qreport.succeeded == len(symbols) - 1,
      f"{qreport.succeeded}")
check("change computed",
      quotes.loc[quotes.symbol == "NVDA", "change_pct"].notna().all())
check("depth present", quotes.loc[quotes.symbol == "AAPL", "bid"].notna().all())
print("   report:", qreport.summary())

bars, breport = prov.histories(symbols, period="5y")
check("bars stacked long", set(bars.columns) == {"symbol", *provider.BAR_COLUMNS})
check("dead symbol has no bars", "SPCX" not in set(bars["symbol"]))
check("bars failure recorded", "SPCX" in breport.failures)

print("\n=== 4. store ===")
store = EquityStore(duckdb.connect(":memory:"))
written = store.upsert_bars(bars)
check("bars written", written == len(bars), f"{written} vs {len(bars)}")
again = store.upsert_bars(bars)
check("re-writing the same window adds nothing", again == 0, f"{again}")

amended = bars[bars.symbol == "NVDA"].copy()
amended.loc[amended.index[-1], "close"] = 1234.5
store.upsert_bars(amended)
check("last bar overwritten in place",
      float(store.bars("NVDA")["close"].iloc[-1]) == 1234.5)
check("no duplicate created",
      store.count("equity_bars") == len(bars))

store.add_quotes(quotes)
check("quotes stored", store.count("equity_quotes") == len(symbols))
check("failed quote stored too",
      not store.latest_quotes(["SPCX"]).empty)
store.add_quotes(quotes)
check("same snapshot is idempotent",
      store.count("equity_quotes") == len(symbols))

store.put_profile("NVDA", FakeBackend().profile("NVDA"))
store.put_profile("NVDA", FakeBackend().profile("NVDA"))
check("profile upserts, not appends",
      store.count("equity_profile") == 1)
check("profile round-trips", store.profile("NVDA")["sector"] == "Technology")
check("profile records cache time", "_cached_at" in store.profile("NVDA"))
check("missing profile is empty dict", store.profile("AAPL") == {})

sparks = store.sparklines(symbols, days=90)
check("sparklines per symbol", len(sparks) == len(symbols) - 1)
check("sparkline windowed", all(len(s) < 100 for s in sparks.values()),
      f"max {max(len(s) for s in sparks.values())}")

print("\n=== 5. analytics ===")
nvda = store.bars("NVDA")
stats = analytics.bar_stats(nvda)
for key in ("last", "high", "low", "range_position", "annualised_vol_pct",
            "ma50", "ma200", "max_drawdown_pct", "window_return_pct"):
    check(f"stat {key}", stats.get(key) is not None)
check("range_position in 0..100", 0 <= stats["range_position"] <= 100)
check("drawdown negative or zero", stats["max_drawdown_pct"] <= 0)
check("peak precedes trough", stats["peak_date"] <= stats["trough_date"])

rets = analytics.period_returns(nvda)
check("all periods present", list(rets["period"]) == [p for p, _ in analytics.PERIODS])
check("1D return finite", pd.notna(rets.loc[rets.period == "1D", "change_pct"].iloc[0]))
check("5Y refused on 3y of data",
      pd.isna(rets.loc[rets.period == "5Y", "change_pct"].iloc[0]))

short = nvda.tail(10)
check("short series gives no 1Y",
      pd.isna(analytics.period_returns(short)
              .loc[lambda d: d.period == "1Y", "change_pct"].iloc[0]))
check("empty bars give empty stats", analytics.bar_stats(pd.DataFrame()) == {})
check("empty bars give empty returns", analytics.period_returns(pd.DataFrame()).empty)

split = nvda.copy()
split.loc[split.index[-5:], "close"] = split.loc[split.index[-5:], "close"] / 4
sp = analytics.bar_stats(split)
check("levels use raw close", sp["last"] == split["close"].iloc[-1])
check("returns use adj_close",
      abs(sp["window_return_pct"] - stats["window_return_pct"]) < 1e-9)

check("spread metrics", analytics.spread_metrics(99.98, 100.02, 100.0)["spread_bps"] > 0)
check("crossed book refused", analytics.spread_metrics(100.5, 100.0) == {})
check("zero bid refused", analytics.spread_metrics(0, 100.0) == {})
check("garbage refused", analytics.spread_metrics(None, "x") == {})
check("sparkline downsamples",
      len(analytics.sparkline_points(nvda["close"], 64)) == 64)
check("sparkline keeps short series whole",
      len(analytics.sparkline_points(nvda["close"].head(10), 64)) == 10)

print("\n=== 6. service ===")
dash = service.dashboard_frame(store)
check("one row per universe symbol", len(dash) == 38)
check("columns as declared", list(dash.columns) == service.DASHBOARD_COLUMNS)
check("sections attached", set(dash["section"]) == set(universe.SECTION_ORDER))
check("prices present", dash["last"].notna().sum() == 37)
check("dead tile carries the note",
      "private" in dash.loc[dash.symbol == "SPCX", "note"].iloc[0].lower())
check("fresh quotes not stale", (~dash.loc[dash.symbol == "NVDA", "stale"]).all())

# A symbol with bars but no quote must fall back to the last close.
store2 = EquityStore(duckdb.connect(":memory:"))
store2.upsert_bars(bars[bars.symbol == "AAPL"])
fallback = service.dashboard_frame(store2, ["AAPL"])
check("falls back to cached bar", fallback["last"].notna().all())
check("fallback is flagged stale", bool(fallback["stale"].iloc[0]))
check("fallback names its source", fallback["source"].iloc[0] == "cached bar")

empty = service.dashboard_frame(EquityStore(duckdb.connect(":memory:")))
check("empty store still renders 38 rows", len(empty) == 38)
check("empty store has no prices", empty["last"].isna().all())

spark = service.dashboard_sparklines(store)
check("sparklines for the grid", len(spark) == 37)
check("sparkline width capped", all(len(v) <= 64 for v in spark.values()))

det = service.detail(store, "NVDA", "6M")
check("detail has bars", det.has_bars)
check("6M window trimmed", len(det.bars) < len(store.bars("NVDA")))
check("returns span full history", len(det.returns) == len(analytics.PERIODS))
check("quote attached", det.quote.get("last") is not None)
check("profile attached", det.profile.get("sector") == "Technology")
check("summary text", det.summary_text.startswith("A fake company"))
check("spread computed", det.spread.get("spread_bps") is not None)

det_max = service.detail(store, "NVDA", "MAX")
check("MAX keeps everything", len(det_max.bars) == len(store.bars("NVDA")))
det_unknown = service.detail(store, "ZZZZ", "1Y")
check("unknown symbol degrades cleanly", not det_unknown.has_bars)
check("^VIX note surfaces", "^VIX" == service.detail(store, "VIX").equity.symbol)

print("\n=== 7. field formatting ===")
check("big T", service.format_big(3.42e12) == "3.42T")
check("big B", service.format_big(1.5e9) == "1.50B")
check("big negative", service.format_big(-2.5e6) == "-2.50M")
check("big None", service.format_big(None) == "--")
check("frac_pct", service.format_field(0.5585, "frac_pct") == "55.85%")
check("yield as fraction", service.format_field(0.0043, "yield") == "0.43%")
check("yield already percent", service.format_field(1.85, "yield") == "1.85%")
check("epoch date", service.format_field(1767225600, "epoch_date") == "2026-01-01")
check("bad epoch survives", service.format_field(1e30, "epoch_date") == "--")
check("missing field", service.format_field(None, "ratio") == "--")
rows = service.profile_rows(FakeBackend().profile("NVDA"), service.PROFILE_FIELDS)
check("profile rows skip absent keys", all(v != "--" for _, v in rows))
check("profile rows labelled", ("Sector", "Technology") in rows)

print("\n=== 8. command parser ===")
def p(text, current=None):
    return parse_equity(text, current=current)

check("EQ is the dashboard", p("EQ").function == "EQ")
check("EQ GO tolerated", p("eq go").function == "EQ")
check("DASH alias", p("dashboard").function == "EQ")
check("EQ NVDA is detail", (p("EQ NVDA").function, p("EQ NVDA").symbol) == ("EQD", "NVDA"))
check("bare known ticker", p("nvda").symbol == "NVDA")
check("bare alias", p("bitcoin").symbol == "BTC-USD")
check("caret ticker", p("^gspc").symbol == "^GSPC")
check("range parsed", p("EQ NVDA 5Y").range_label == "5Y")
check("range order free", p("EQ 5Y NVDA").symbol == "NVDA")
check("default range", p("EQ NVDA").range_label == "1Y")
check("EQ REFRESH refreshes the grid", p("EQ REFRESH").function == "EQREFRESH")
check("symbol refresh", (p("EQ NVDA REFRESH").refresh, p("EQ NVDA REFRESH").symbol) == (True, "NVDA"))
check("bare range keeps loaded symbol",
      (p("5Y", current="AAPL").function, p("5Y", current="AAPL").symbol) == ("EQD", "AAPL"))
check("EQ with ad-hoc ticker", p("EQ SHEL").symbol == "SHEL")
check("filler word dropped", p("EQ NVDA DES").symbol == "NVDA")

check("commodity ticker not ours", p("API4") is None)
check("CL stays a commodity", p("CL") is None)
check("NG stays a commodity", p("NG") is None)
check("EQ CL reaches the equity", p("EQ CL").symbol == "CL")
check("unknown bare token not ours", p("ZZZZ") is None)
check("hyphen pair not stolen", p("API2-API4") is None)
check("empty is not ours", p("") is None)
check("commodity function not ours", p("CRV") is None)

print("\n=== 9. refresh end to end ===")
store3 = EquityStore(duckdb.connect(":memory:"))
steps = []
result = service.refresh(store3, ["NVDA", "AAPL", "SPCX"], provider=prov,
                         period="1y", deep=True, progress=steps.append)
check("refresh reports backend", result.backend == "fake")
check("bars landed", store3.count("equity_bars") > 400)
check("quotes landed", store3.count("equity_quotes") == 3)
check("dead symbol counted as failure", "SPCX" in result.quotes.failures)
check("progress reported", len(steps) == 2, str(steps))
print("   summary:", result.summary())

one = service.refresh_symbol(store3, "MSFT", provider=prov, period="1y")
check("single-symbol refresh stores profile", one.profiles == 1)
check("profile readable", store3.profile("MSFT")["longName"] == "MSFT Inc")


class BrokenBackend(provider.Backend):
    name = "broken"
    def history(self, *a): raise ConnectionError("yahoo unreachable")
    def quote(self, *a, **k): raise ConnectionError("yahoo unreachable")

broken = service.refresh(EquityStore(duckdb.connect(":memory:")),
                         ["NVDA", "AAPL"],
                         provider=provider.YahooProvider(backend=BrokenBackend()))
check("total outage does not raise", isinstance(broken, service.RefreshResult))
check("outage counted as failures", broken.quotes.failed == 2)
check("outage summary readable", "0/2" in broken.summary())
# Regression: under pandas 3 an all-failed batch produced a quote_time
# column of every-None, which fillna turned into object dtype and the
# .dt accessor then rejected - taking the whole write down.
check("outage still writes its rows", not broken.errors, str(broken.errors))
outage_store = EquityStore(duckdb.connect(":memory:"))
service.refresh(outage_store, ["NVDA", "AAPL"], with_bars=False,
                provider=provider.YahooProvider(backend=BrokenBackend()))
check("failed quotes are persisted",
      outage_store.count("equity_quotes") == 2,
      str(outage_store.count("equity_quotes")))
stamped = outage_store.latest_quotes(["NVDA"])
check("failed quote carries a timestamp",
      not stamped.empty and pd.notna(stamped["quote_time"].iloc[0]))
check("failed quote carries its reason",
      bool(stamped["error"].iloc[0]), str(stamped["error"].iloc[0]))
outage_dash = service.dashboard_frame(outage_store, ["NVDA"])
# Not "stale": the fetch is recent, it just came back empty. The tile
# reads "no data", which takes precedence over the staleness flag.
check("outage tile has no price", outage_dash["last"].isna().all())
check("outage tile is fresh, not stale",
      not bool(outage_dash["stale"].iloc[0]))
check("outage tile keeps the reason",
      bool(outage_dash["error"].iloc[0]), str(outage_dash["error"].iloc[0]))
print("   summary:", broken.summary())

print("\n" + "=" * 60)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    for name in FAIL:
        print("  FAILED:", name)
    sys.exit(1)

