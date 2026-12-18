"""Yahoo front-month commodities: registry, units, dating, sync, spreads.

No network: Yahoo is replaced by a fake connector returning bars in the
provider's shape.

    python tests/test_yahoo_commodities.py
"""
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import duckdb
import pandas as pd

from finalterminal.analytics.spreads import hub_spread, tonne_basis, units_comparable
from finalterminal.analytics.summary import monitor_frame
from finalterminal.core.command import parse
from finalterminal.core.symbols import INSTRUMENTS, INSTRUMENTS_BY_KEY
from finalterminal.data.boards import intraday, latest_moves
from finalterminal.data.connectors import closes_to_opens, parse_contract, repair_recent
from finalterminal.data.connectors.excel_curves import (
    load_future_curve_history, merge_future_curve_workbook)
from finalterminal.data.connectors.yahoo_history import YahooHistoryConnector
from finalterminal.data.store import Store
from finalterminal.data.yahoo_sync import contract_snapshot, poll_yahoo, sync_yahoo
from finalterminal.equities import universe
from finalterminal.equities.command import parse_equity

PASS, FAIL = [], []


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}"
          + (f"   {detail}" if detail else ""))


TMP = Path(tempfile.mkdtemp(prefix="commodex_yahoo_"))
YAHOO = [i for i in INSTRUMENTS if i.source == "yahoo"]

print("\n=== registry ===")
check("21 Yahoo instruments", len(YAHOO) == 21, str(len(YAHOO)))
aliases = [a.upper() for i in INSTRUMENTS for a in (i.key, *i.aliases)]
dupes = sorted({a for a in aliases if aliases.count(a) > 1})
check("no alias names two instruments (the index would silently keep one)",
      not dupes, str(dupes))
check("the eSignal aliases still resolve as before",
      [parse(t).legs for t in ("CL", "NG", "RB", "COPPER", "BRENT")]
      == [["WTI"], ["HH"], ["API4"], ["CU"], ["BRN"]])
stolen = [a for i in YAHOO for a in (i.key, *i.aliases)
          if universe.resolve(a, strict=True) is not None]
check("no Yahoo commodity name is claimed by the equity router", not stolen, str(stolen))
check("the Yahoo ticker works as typed",
      (parse("GC=F HIST").function, parse("GC=F HIST").legs) == ("HIST", ["GOLD"]))
check("a bare Yahoo-only ticker opens its history, not a one-point curve",
      parse("RBOB").function == "HIST" and parse("API4").function == "CRV")
check("... while one with an eSignal board (CORN: ZC, since 2026-10-02) opens its curve",
      parse("CORN").function == "CRV")
check("EQ still reaches Yahoo's own equity screen for the ticker",
      parse_equity("EQ GC=F").symbol == "GC=F")
check("none carries a calorific value", all(i.cv_kcal_nar is None for i in YAHOO))
check("KE=F is named for what it is",
      "KC HRW" in INSTRUMENTS_BY_KEY["WHEAT"].name)

print("\n=== per-tonne factors (hand-computed) ===")
LB = 2204.62262


def per_t(key, price):
    return price * INSTRUMENTS_BY_KEY[key].per_tonne[0]


cases = {
    "HG": (6.6445, 6.6445 * LB),                    # USD/lb
    "CORN": (522.5, 5.225 * LB / 56),                # USc/bu, 56 lb bushel
    "WHEAT": (737.0, 7.37 * LB / 60),                # USc/bu, 60 lb
    "SOY": (1295.0, 12.95 * LB / 60),
    "OATS": (422.0, 4.22 * LB / 32),
    "RICE": (16.48, 16.48 * LB / 100),               # USD/cwt
    "SOYMEAL": (358.8, 358.8 * 1000 / 907.18474),    # USD/short ton
    "SOYOIL": (68.66, 0.6866 * LB),                  # USc/lb
    "COFFEE": (283.05, 2.8305 * LB),
    "SUGAR": (18.83, 0.1883 * LB),
}
for key, (price, expected) in cases.items():
    got = per_t(key, price)
    check(f"{key}: {price} {INSTRUMENTS_BY_KEY[key].price_unit} = {expected:,.2f} USD/t",
          abs(got - expected) < 1e-6 * expected, f"{got:,.4f}")
check("cocoa is already per tonne", INSTRUMENTS_BY_KEY["COCOA"].per_tonne == (1.0, "USD")
      and not INSTRUMENTS_BY_KEY["COCOA"].converts_to_tonne)
check("no tonne for gold, heating oil or gas",
      all(INSTRUMENTS_BY_KEY[k].per_tonne is None for k in ("GOLD", "HO", "RBOB", "HH.Y", "TTF.Y")))

print("\n=== closes become the next session's opens ===")
bars = pd.DataFrame({
    "date": pd.to_datetime(["2026-09-24", "2026-09-25", "2026-09-28", "2026-09-29"]),
    "close": [100.0, 101.0, 0.0, 97.08]})
opens = closes_to_opens(bars)
check("each close is filed under the next bar's date",
      list(zip(opens["date"].dt.strftime("%m-%d"), opens["last"]))
      == [("09-25", 100.0), ("09-26", 101.0)][:1] + [("09-28", 101.0)],
      str(list(zip(opens["date"].dt.strftime("%m-%d"), opens["last"]))))
check("the weekend is skipped by Yahoo's own calendar, not guessed",
      "09-26" not in set(opens["date"].dt.strftime("%m-%d")))
check("the newest bar's live price is never used", 97.08 not in set(opens["last"]))
check("a zero close is a gap, not a price", 0.0 not in set(opens["last"]))
negative = closes_to_opens(pd.DataFrame({
    "date": pd.to_datetime(["2020-04-20", "2020-04-21"]), "close": [-37.63, 10.01]}))
check("a negative settlement is kept (WTI, 2020-04-20)",
      negative["last"].tolist() == [-37.63])
check("all rank 0, labelled Spot",
      set(opens["maturity_rank"]) == {0} and set(opens["maturity"]) == {"Spot"})


class FakeYahoo(YahooHistoryConnector):
    """The real connector over canned bars: only the download is faked,
    plus which contract each continuous ticker follows."""

    def __init__(self, series, fronts=None):
        super().__init__(provider=object())
        self.series = series
        self.fronts = fronts or {}
        self.calls = []

    def fetch_bars(self, ticker, period="max"):
        self.calls.append(ticker)
        result = self.series[ticker]
        if isinstance(result, Exception):
            raise result
        if period != "max":                 # "1mo" / "5d": the recent tail
            days = {"1mo": 31, "5d": 7}[period]
            result = result[result["date"] > result["date"].max() - pd.Timedelta(days=days)]
        return result.copy()

    def front_contract(self, ticker):
        return self.fronts.get(ticker)


def history(start, end, base):
    days = pd.bdate_range(start, end)
    return pd.DataFrame({"date": days, "close": [base + i * 0.01 for i in range(len(days))]})


def bars(rows):
    """[(date, close)] or [(date, open, high, low, close)] -> provider bars."""
    frame = pd.DataFrame([r if len(r) == 5 else (r[0], None, None, None, r[1]) for r in rows],
                         columns=["date", "open", "high", "low", "close"])
    frame["date"] = pd.to_datetime(frame["date"])
    return frame


print("\n=== contract codes ===")
check("GCZ26.CMX is gold, Dec'26",
      parse_contract("GCZ26.CMX") == ("GC", pd.Timestamp("2026-12-01"), "Dec'26"))
check("PLF27.NYM splits as PL / F / 27, not PLF / 2 / 7",
      parse_contract("PLF27.NYM")[:1] == ("PL",) and parse_contract("PLF27.NYM")[2] == "Jan'27")
check("a continuous ticker or junk is not a contract",
      parse_contract("GC=F") == (None, None, None) and parse_contract(None)[0] is None)

print("\n=== recent opens repaired from the front contract ===")
# 2026-09-29: GC=F had no bar for Monday 28 Sep although GCZ26 settled
# 4,168.40 that day, so the 29th inherited Friday's close as its open.
continuous = bars([("2026-09-23", 4290.0), ("2026-09-24", 4300.0),
                   ("2026-09-25", 4321.2), ("2026-09-29", 4190.0)])
contract = bars([("2026-09-23", 4290.0), ("2026-09-24", 4300.0), ("2026-09-25", 4321.2),
                 ("2026-09-28", 4168.4), ("2026-09-29", 4190.0)])
opens = closes_to_opens(continuous)
fixed, changed = repair_recent(opens, continuous, contract)
got = dict(zip(fixed["date"].dt.strftime("%m-%d"), fixed["last"]))
check("29 Sep opens at the 28 Sep settlement Yahoo's continuous series lost",
      got.get("09-29") == 4168.4, str(got))
check("28 Sep appears, opening at Friday's close", got.get("09-28") == 4321.2)
check("two points counted, earlier days untouched",
      changed == 2 and got["09-24"] == 4290.0 and got["09-25"] == 4300.0, str(changed))

# A roll inside the window: the continuous series followed the old
# contract until 24 Sep, so only the days since then may be repaired.
old_then_new = bars([("2026-09-22", 90.0), ("2026-09-23", 91.0), ("2026-09-24", 97.0),
                     ("2026-09-25", 97.5), ("2026-09-29", 96.9)])
new_only = bars([("2026-09-22", 96.0), ("2026-09-23", 96.5), ("2026-09-24", 97.0),
                 ("2026-09-25", 97.5), ("2026-09-28", 97.83), ("2026-09-29", 96.9)])
fixed, changed = repair_recent(closes_to_opens(old_then_new), old_then_new, new_only)
got = dict(zip(fixed["date"].dt.strftime("%m-%d"), fixed["last"]))
check("before the roll the continuous series keeps its own opens",
      got["09-23"] == 90.0 and got["09-24"] == 91.0, str(got))
check("after it, the missing session is filled", got["09-29"] == 97.83 and changed == 2,
      f"{got} {changed}")

mid_roll = bars([("2026-09-24", 105.0), ("2026-09-25", 105.28), ("2026-09-29", 96.9)])
_, changed = repair_recent(closes_to_opens(mid_roll), mid_roll, new_only)
check("latest settled closes differ (mid-roll): nothing repaired", changed == 0)
_, changed = repair_recent(closes_to_opens(continuous), continuous, bars([]))
check("no contract bars: nothing repaired", changed == 0)

print("\n=== sync ===")
gold, corn = INSTRUMENTS_BY_KEY["GOLD"], INSTRUMENTS_BY_KEY["CORN"]
fake = FakeYahoo({"GC=F": history("2000-08-30", "2026-09-29", 280.0),
                  "ZC=F": history("2000-07-17", "2026-09-29", 180.0)},
                 {"GC=F": "GCZ26.CMX", "ZC=F": "ZCZ26.CBT"})
fake.series["GCZ26.CMX"] = fake.series["GC=F"]
fake.series["ZCZ26.CBT"] = fake.series["ZC=F"]
store = Store(duckdb.connect(":memory:"))
out = TMP / "yahoo"
result = sync_yahoo(store, [gold, corn], fake, today=date(2026, 9, 29), directory=out)
check("both synced", set(result.synced) == {"GOLD", "CORN"}, result.summary())
n = store.sql("SELECT count(*) FROM curve_history WHERE instrument='GOLD' AND source='yahoo'").iloc[0, 0]
check("26 years stored for gold", n > 6700, f"{n:,}")
book = load_future_curve_history(out / "GOLDFutureCurves.xlsx")
check("Excel history written in the archive layout, Spot row",
      set(book["maturity_rank"]) == {0} and len(book) == n, f"{len(book):,} points")

fake.calls.clear()
again = sync_yahoo(store, [gold, corn], fake, today=date(2026, 9, 29), directory=out)
check("a current series is skipped without a request",
      not fake.calls and set(again.current) == {"GOLD", "CORN"}, str(fake.calls))
check("each series' front contract is recorded",
      dict(store.sql("SELECT instrument, contract FROM yahoo_fronts").values.tolist())
      == {"GOLD": "GCZ26.CMX", "CORN": "ZCZ26.CBT"})
friday = FakeYahoo({"GC=F": history("2026-01-02", "2026-10-02", 280.0)}, {"GC=F": "GCZ26.CMX"})
friday.series["GCZ26.CMX"] = friday.series["GC=F"]
wk_store = Store(duckdb.connect(":memory:"))
sync_yahoo(wk_store, [gold], friday, today=date(2026, 10, 2), directory=TMP / "wk")
friday.calls.clear()
for day in (date(2026, 10, 3), date(2026, 10, 4)):
    weekend = sync_yahoo(wk_store, [gold], friday, today=day, directory=TMP / "wk")
check("on the weekend, a series ending Friday is current - no requests",
      not friday.calls and weekend.current == ["GOLD"], str(friday.calls))
monday = sync_yahoo(wk_store, [gold], friday, today=date(2026, 10, 5), directory=TMP / "wk")
check("on Monday it is due again (the series, then its contract)",
      friday.calls == ["GC=F", "GCZ26.CMX"], str(friday.calls))
no_front = FakeYahoo({"GC=F": history("2026-01-02", "2026-10-02", 280.0)})
nf_store = Store(duckdb.connect(":memory:"))
sync_yahoo(nf_store, [gold], no_front, today=date(2026, 10, 2), directory=TMP / "nf")
no_front.calls.clear()
sync_yahoo(nf_store, [gold], no_front, today=date(2026, 10, 2), directory=TMP / "nf")
check("with the front contract unknown, the next sync asks again",
      no_front.calls == ["GC=F"], str(no_front.calls))

gap_store = Store(duckdb.connect(":memory:"))
gap = FakeYahoo({"GC=F": continuous, "GCZ26.CMX": contract}, {"GC=F": "GCZ26.CMX"})
repaired = sync_yahoo(gap_store, [gold], gap, today=date(2026, 9, 29), directory=TMP / "gap")
stored = gap_store.sql("SELECT date, last FROM curve_history WHERE instrument = 'GOLD' "
                       "ORDER BY date")
check("sync stores the repaired open", stored["last"].iloc[-1] == 4168.4
      and repaired.repaired == {"GOLD": 2}, f"{stored.values.tolist()} {repaired.summary()}")
check("and the summary says so", "repaired from contract: GOLD 2" in repaired.summary(),
      repaired.summary())
book = load_future_curve_history(TMP / "gap" / "GOLDFutureCurves.xlsx")
check("the Excel mirror carries it too", book["last"].iloc[-1] == 4168.4)
check("the session bars behind HIST's daily candles are stored too (all but the live one)",
      repaired.bars.get("GOLD") == len(continuous) - 1
      and len(gap_store.ohlc_bars("GOLD")) == len(continuous) - 1)

fake.series["GC=F"] = history("2025-01-01", "2026-09-30", 280.0)     # truncated
stale = sync_yahoo(store, [gold], fake, today=date(2026, 9, 30), directory=out)
check("a truncated Yahoo download is refused", "GOLD" in stale.refused,
      stale.refused.get("GOLD", ""))
kept = store.sql("SELECT count(*) FROM curve_history WHERE instrument='GOLD'").iloc[0, 0]
check("and the stored history is untouched", kept == n)

# December 2026: Yahoo deleted 17 Sunday bars of 2000-2001 from ZR=F, and RICE
# stopped updating - the download was shorter than the store.
def candles(start, end):
    closes = history(start, end, 280.0)
    return closes.assign(open=closes["close"], high=closes["close"] + 1, low=closes["close"] - 1)


full = candles("2025-01-01", "2026-09-29")
pruned = candles("2025-01-01", "2026-10-01")
pruned = pruned.drop(index=pruned.index[[20, 25, 30]]).reset_index(drop=True)
rice_like = FakeYahoo({"GC=F": full})
rs = Store(duckdb.connect(":memory:"))
sync_yahoo(rs, [gold], rice_like, today=date(2026, 9, 29), directory=TMP / "pruned")
held = rs.sql("SELECT date, last FROM curve_history ORDER BY date")
held_bars = len(rs.ohlc_bars("GOLD"))
rice_like.series["GC=F"] = pruned
after = sync_yahoo(rs, [gold], rice_like, today=date(2026, 10, 1), directory=TMP / "pruned")
now_held = rs.sql("SELECT date, last FROM curve_history ORDER BY date")
check("a few old days deleted at Yahoo do not block the new ones",
      not after.refused and after.kept == {"GOLD": 3} and len(now_held) == len(held) + 2,
      f"{after.summary()} {len(held)} -> {len(now_held)}")
check("and the old days stay, in the prices and in the candles",
      set(held["date"]) <= set(now_held["date"]) and len(rs.ohlc_bars("GOLD")) == held_bars + 2,
      f"{held_bars} -> {len(rs.ohlc_bars('GOLD'))}, {len(held)} -> {len(now_held)}")

fake.series["GC=F"] = ConnectionError("down")
failed = sync_yahoo(store, [gold], fake, today=date(2026, 9, 30), directory=out)
check("a failed download is reported, not raised", "GOLD" in failed.failures)

print("\n=== workbook merge: a record versus a mirror ===")
path = TMP / "merge" / "XFutureCurves.xlsx"
first = pd.DataFrame({"date": pd.to_datetime(["2026-09-28", "2026-09-29"]),
                      "maturity": "Spot", "maturity_rank": 0, "last": [4321.2, 4321.2]})
merge_future_curve_workbook(path, first)
correction = first.assign(last=[4321.2, 4168.4])
kept = merge_future_curve_workbook(path, correction)
check("by default a differing value is a conflict and left alone (eSignal opens)",
      kept["conflicts"] == 1 and not kept["written"]
      and load_future_curve_history(path)["last"].iloc[-1] == 4321.2, str(kept))
mirror = merge_future_curve_workbook(path, correction, overwrite=True)
check("with overwrite the correction wins (Yahoo mirror)",
      mirror["corrected"] == 1 and mirror["written"]
      and load_future_curve_history(path)["last"].iloc[-1] == 4168.4, str(mirror))

print("\n=== the 15-minute price: front contract against its own settlement ===")
brn, cocoa = INSTRUMENTS_BY_KEY["BRN.Y"], INSTRUMENTS_BY_KEY["COCOA"]
bz = bars([("2026-09-25", 97.1, 98.0, 96.5, 97.5), ("2026-09-28", 97.4, 98.2, 97.0, 97.83),
           ("2026-09-29", 97.9, 98.1, 96.5, 96.92)])
row = contract_snapshot(brn, "BZZ26.NYM", bz, datetime(2026, 9, 29, 13, 0)).iloc[0]
check("last is the live price, change against Dec'26's own 97.83 settle",
      row["last"] == 96.92 and abs(row["change"] - (96.92 - 97.83)) < 1e-9
      and row["month"] == "Dec'26" and row["time"] == "15:00", str(row.to_dict()))
check("the session's open, high and low are carried",
      (row["open"], row["high"], row["low"]) == (97.9, 98.1, 96.5))
cc = bars([("2026-09-25", 7010.0), ("2026-09-28", 7093.0)])
row = contract_snapshot(cocoa, "CCZ26.NYB", cc, datetime(2026, 9, 29, 6, 0)).iloc[0]
check("before its session opens (cocoa, 08:00) the move is zero, not yesterday's",
      row["last"] == 7093.0 and row["change"] == 0 and row["open"] is None, str(row.to_dict()))
gc_week = bars([("2026-10-01", 4200.0), ("2026-10-02", 4230.0)])
row = contract_snapshot(gold, "GCZ26.CMX", gc_week, datetime(2026, 10, 3, 10, 0)).iloc[0]
check("at the weekend Friday's move stays on screen, as on the boards",
      row["change"] == 30.0)
check("one bar is not enough to know a settlement",
      contract_snapshot(gold, "GCZ26.CMX", bars([("2026-09-29", 1.0)]),
                        datetime(2026, 9, 29, 13, 0)) is None)

# 2026-09-29: BZ=F had rolled to Dec'26 while the stored open was Nov'26's
# 105.28 settle - an -8.36 "move" if the two are compared.
poll_store = Store(duckdb.connect(":memory:"))
poll_store.add_curve_history("BRN.Y", pd.DataFrame({
    "date": pd.to_datetime(["2026-09-28", "2026-09-29"]), "maturity": "Spot",
    "maturity_rank": 0, "last": [104.9, 105.28]}), source="yahoo")
poll_store.conn.execute("INSERT INTO yahoo_fronts VALUES ('BRN.Y', 'BZ=F', 'BZZ26.NYM', ?)",
                        [datetime(2026, 9, 29, 6, 0)])
poller = FakeYahoo({"BZZ26.NYM": bz, "GCZ26.CMX": contract}, {"GC=F": "GCZ26.CMX"})
polled = poll_yahoo(poll_store, [brn, gold], poller, now=datetime(2026, 9, 29, 13, 0))
check("both priced - gold's contract asked for, as none was stored",
      set(polled.prices) == {"BRN.Y", "GOLD"} and polled.quotes_added == 2, polled.summary())
check("prices come from the contracts, never the continuous tickers",
      sorted(poller.calls) == ["BZZ26.NYM", "GCZ26.CMX"], str(poller.calls))
moves = latest_moves(poll_store, day=date(2026, 9, 29))
check("Brent's move is -0.91 against Dec'26, not -8.36 against the stored open",
      abs(moves["BRN.Y"]["move"] + 0.91) < 1e-9 and moves["BRN.Y"]["contract"] == "Dec'26",
      str(moves.get("BRN.Y")))
check("gold's move is against the 4,168.40 settle its continuous series lost",
      abs(moves["GOLD"]["open"] - 4168.4) < 1e-9 and abs(moves["GOLD"]["move"] - 21.6) < 1e-9)
view = intraday(poll_store, "BRN.Y", day=date(2026, 9, 29))
check("DAY has the contract, its open taken from the quote",
      len(view.table) == 1 and view.table.iloc[0]["open_source"] == "quote"
      and abs(view.table.iloc[0]["open"] - 97.83) < 1e-9, str(view.table.to_dict("records")))

later = bz.copy()
later.loc[later.index[-1], "close"] = 97.2
poll_yahoo(poll_store, [brn], FakeYahoo({"BZZ26.NYM": later}),
           now=datetime(2026, 9, 29, 13, 15))
view = intraday(poll_store, "BRN.Y", day=date(2026, 9, 29))
check("the next poll extends the day's path", view.polls == 2 and len(view.path) == 2)
mon = monitor_frame(poll_store, day=date(2026, 9, 29)).set_index("key")
check("MON shows Last, Today % and which contract and poll",
      mon.loc["BRN.Y", "last_price"] == 97.2
      and abs(mon.loc["BRN.Y", "today_pct"] - 100 * (97.2 / 97.83 - 1)) < 1e-9
      and mon.loc["BRN.Y", "polled"] == "Dec'26 15:15"
      and mon.loc["BRN.Y", "spot"] == 105.28,
      str(mon.loc["BRN.Y", ["spot", "last_price", "today_pct", "polled"]].to_dict()))
check("an instrument not polled today has no Last",
      pd.isna(mon.loc["CORN", "last_price"]) and pd.isna(mon.loc["CORN", "polled"]))

broken = poll_yahoo(poll_store, [brn, cocoa], FakeYahoo({}),
                    now=datetime(2026, 9, 29, 13, 30))
check("a failed contract and an unknown front are reported, not raised",
      set(broken.failures) == {"BRN.Y", "COCOA"}
      and broken.failures["COCOA"] == "front contract unknown", str(broken.failures))

saturday = FakeYahoo({"BZZ26.NYM": later})
quotes_before = poll_store.count("quotes")
closed = poll_yahoo(poll_store, [brn], saturday, now=datetime(2026, 10, 3, 8, 0))
check("at the weekend no Yahoo price is requested or stored",
      closed.closed and not saturday.calls and poll_store.count("quotes") == quotes_before
      and closed.summary() == "", str(saturday.calls))

print("\n=== spreads across units ===")
store = Store(duckdb.connect(":memory:"))
days = pd.to_datetime(["2026-09-25", "2026-09-28", "2026-09-29"])
store.add_curve_history("HG", pd.DataFrame({"date": days, "maturity": "Spot",
                        "maturity_rank": 0, "last": [6.60, 6.62, 6.6445]}), source="yahoo")
store.add_curve_history("CU", pd.DataFrame({"date": days, "maturity": "Spot",
                        "maturity_rank": 0, "last": [14450.0, 14470.0, 14479.0]}),
                        source="esignal_board")
check("COMEX vs LME copper is comparable once converted",
      units_comparable("HG", "CU") and tonne_basis("HG", "CU") == "USD")
check("TTF vs JKM is still refused", not units_comparable("TTF", "JKM"))
check("Brent vs Brent.Y needs no conversion",
      units_comparable("BRN", "BRN.Y") and tonne_basis("BRN", "BRN.Y") is None)
frame = hub_spread(store, "HG", "CU")
last = frame.iloc[-1]
check("the spread is taken in USD/t",
      abs(last["spread"] - (6.6445 * LB - 14479.0)) < 0.01
      and frame.attrs["unit_a"] == "USD/MT (converted)",
      f"{last['spread']:+,.2f} {frame.attrs['unit_a']}")

print("\n" + "=" * 60)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
for name in FAIL:
    print("  FAILED:", name)
sys.exit(1 if FAIL else 0)
