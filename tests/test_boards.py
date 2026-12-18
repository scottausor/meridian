"""Board polling, daily opens and their workbooks - no network, fixed clock.

    python tests/test_boards.py
"""
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import duckdb
import openpyxl
import pandas as pd

from finalterminal.core.symbols import INSTRUMENTS_BY_KEY
from finalterminal.data import boards, curve_files
from finalterminal.data.connectors.excel_curves import (
    load_future_curve_history, merge_future_curve_workbook)
from finalterminal.data.store import Store

PASS, FAIL = [], []


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}"
          + (f"   {detail}" if detail else ""))


TMP = Path(tempfile.mkdtemp(prefix="commodex_boards_"))
utc = datetime            # every stamp below is naive UTC; CEST = UTC+2


def board(rows):
    """A board in the connector's STANDARD_COLUMNS shape.

    rows: (month, last, change[, time]) - month like "Oct'26", change may
    be None. As on the real boards, an untraded contract carries the
    13:00:00 stamp and a traded one its trade time (UK clock) - 07:05:00
    unless given, before every daytime poll below.
    """
    out = []
    for row in rows:
        m, last, change = row[:3]
        time_ = row[3] if len(row) > 3 else ("13:00:00" if change is None else "07:05:00")
        out.append({"description": "TEST", "symbol": f"T {m}", "month": m, "last": last,
                    "change": change, "chg_pct": None, "open": None, "high": None,
                    "low": None, "time": time_})
    return pd.DataFrame(out)


class FakeConnector:
    def __init__(self):
        self.boards = {}
    def fetch(self, url):
        result = self.boards.get(url)
        if isinstance(result, Exception):
            raise result
        return result.copy()


print("\n=== when a poll may record the day's open (Zurich time) ===")
check("weekday morning", boards.open_trade_date(utc(2026, 9, 29, 7, 0)) == date(2026, 9, 29))
check("17:59 CEST still inside", boards.open_trade_date(utc(2026, 9, 29, 15, 59)) == date(2026, 9, 29))
check("18:00 CEST is outside", boards.open_trade_date(utc(2026, 9, 29, 16, 0)) is None)
check("evening is outside", boards.open_trade_date(utc(2026, 9, 29, 19, 14)) is None)
check("just after midnight counts for the new day",
      boards.open_trade_date(utc(2026, 9, 28, 22, 30)) == date(2026, 9, 29))
check("Saturday is outside", boards.open_trade_date(utc(2026, 10, 3, 9, 0)) is None)
check("Sunday is outside", boards.open_trade_date(utc(2026, 10, 4, 9, 0)) is None)
check("winter time: 17:59 CET inside", boards.open_trade_date(utc(2026, 12, 1, 16, 59)) == date(2026, 12, 1))
check("winter time: 18:00 CET outside", boards.open_trade_date(utc(2026, 12, 1, 17, 0)) is None)

print("\n=== opens from one board ===")
snap = pd.DataFrame({
    "contract_month": pd.to_datetime(["2026-08-01", "2026-12-01", "2026-10-01",
                                      "2026-11-01", "2026-11-01", "2027-01-01"]),
    "symbol": ["expired", "dec", "oct", "nov", "nov-options", "jan"],
    "last": [99.0, 103.0, 101.0, 102.5, 7.0, None],
    "change": [None, 1.5, None, -0.5, None, None]})
opens = boards.board_opens(snap, date(2026, 9, 29))
check("expired months dropped", "expired" not in set(opens["symbol"]))
check("unpriced contracts dropped", "jan" not in set(opens["symbol"]))
check("positions follow contract month",
      list(opens["symbol"]) == ["oct", "nov", "dec"], str(list(opens["symbol"])))
check("a duplicate month keeps the first row", "nov-options" not in set(opens["symbol"]))
check("open = last - change",
      float(opens.loc[opens["symbol"] == "dec", "open"].iloc[0]) == 101.5)
check("missing change means untraded: open = last",
      float(opens.loc[opens["symbol"] == "oct", "open"].iloc[0]) == 101.0)
check("positions start at 0", list(opens["position"]) == [0, 1, 2])

print("\n=== recording opens ===")
store = Store(duckdb.connect(":memory:"))
morning = utc(2026, 9, 29, 7, 30)          # 09:30 CEST Tuesday
first = board([("Oct'26", 124.30, None), ("Nov'26", 124.15, None), ("Dec'26", 124.0, 0.5)])
store.add_quotes("API4", first, source="esignal", scraped_at=morning)
capture = boards.record_opens(store, "API4", morning)
check("first poll of the day records every contract", capture.recorded == 3)
stored = store.sql("SELECT open FROM daily_opens ORDER BY contract_month")["open"].tolist()
check("recorded values", stored == [124.30, 124.15, 123.5], str(stored))

later = utc(2026, 9, 29, 10, 0)
store.add_quotes("API4", first.assign(last=[124.30, 124.15, 124.4],
                                      change=[None, None, 0.9]),
                 source="esignal", scraped_at=later)
capture = boards.record_opens(store, "API4", later)
check("a later poll with the same opens only confirms",
      (capture.recorded, capture.confirmed, capture.discrepancies) == (0, 3, 0),
      str((capture.recorded, capture.confirmed, capture.discrepancies)))

flip = utc(2026, 9, 29, 12, 0)
moved = board([("Oct'26", 125.0, None), ("Nov'26", 124.15, None),
               ("Dec'26", 124.0, 0.5), ("Jan'27", 123.8, None)])
store.add_quotes("API4", moved, source="esignal", scraped_at=flip)
capture = boards.record_opens(store, "API4", flip)
check("a changed reference is flagged, not written",
      capture.discrepancies == 1 and abs(capture.max_difference - 0.7) < 1e-9,
      f"{capture.discrepancies} max {capture.max_difference}")
check("the first capture stands",
      store.sql("SELECT open FROM daily_opens WHERE contract_month='2026-10-01'").iloc[0, 0] == 124.30)
check("a newly priced contract is filled in", capture.recorded == 1)

evening = utc(2026, 9, 29, 19, 14)
store.add_quotes("API4", board([("Oct'26", 126.0, None)]), source="esignal",
                 scraped_at=evening)
capture = boards.record_opens(store, "API4", evening)
check("an evening poll records nothing", capture.recorded == 0 and "tomorrow" in capture.reason,
      capture.reason)

print("\n=== overnight: yesterday's change still on the board ===")
# The real boards of 2026-09-30, 00:37 and 01:48 Zurich (22:37Z, 23:48Z).
# At 00:37 `last` was already the new settlement - the true open - while
# the contracts that had traded kept the previous day's change.
check("trade day, UK clock: 22:00:00 seen at 23:37 UK is yesterday's",
      boards.trade_day("22:00:00", utc(2026, 9, 29, 22, 37), "API2") == date(2026, 9, 29))
check("a time later than the board's clock is yesterday's",
      boards.trade_day("16:30:38", utc(2026, 9, 29, 23, 48), "API2") == date(2026, 9, 29))
check("a morning trade is today's",
      boards.trade_day("09:35:12", utc(2026, 9, 30, 8, 58), "API2") == date(2026, 9, 30))
check("Henry Hub: New York clock, and 18:27 ET already trades the next CME day",
      boards.trade_day("18:27:02", utc(2026, 9, 29, 22, 37), "HH") == date(2026, 9, 30))
check("an unreadable time is no day", boards.trade_day("--", utc(2026, 9, 30, 8, 0)) is None)

night = Store(duckdb.connect(":memory:"))
t0037, t0148, t1058 = utc(2026, 9, 29, 22, 37), utc(2026, 9, 29, 23, 48), utc(2026, 9, 30, 8, 58)
night.add_quotes("API2", board([("Oct'26", 137.30, -0.60, "22:00:00"),
                                 ("Nov'26", 136.70, -0.85, "22:00:00"),
                                 ("Jan'27", 136.45, None, "22:00:00")]),
                 source="esignal", scraped_at=t0037)
capture = boards.record_opens(night, "API2", t0037)
check("00:37: two contracts still show yesterday's change - the whole board waits",
      (capture.recorded, capture.deferred) == (0, 2) and "whole" in capture.reason,
      str((capture.recorded, capture.deferred, capture.reason)))
check("nothing recorded from last - yesterday's change (137.90)",
      night.sql("SELECT count(*) FROM daily_opens WHERE open > 137.5").iloc[0, 0] == 0)
night.add_quotes("API2", board([("Oct'26", 137.30, None, "22:00:00"),
                                 ("Nov'26", 136.70, None, "22:00:00"),
                                 ("Jan'27", 136.45, None, "22:00:00")]),
                 source="esignal", scraped_at=t0148)
capture = boards.record_opens(night, "API2", t0148)
check("01:48: change cleared, the whole board is recorded at once",
      capture.recorded == 3 and night.sql(
          "SELECT open FROM daily_opens ORDER BY contract_month")["open"].tolist()
      == [137.30, 136.70, 136.45])
night.add_quotes("API2", board([("Oct'26", 138.50, 1.20, "09:35:12"),
                                 ("Nov'26", 137.00, 0.30, "09:03:13"),
                                 ("Jan'27", 136.45, None)]),
                 source="esignal", scraped_at=t1058)
capture = boards.record_opens(night, "API2", t1058)
check("10:58: today's trades confirm them (last - today's change)",
      (capture.confirmed, capture.discrepancies) == (3, 0),
      str((capture.confirmed, capture.discrepancies)))
night.add_quotes("BRN", board([("Nov'26", 102.59, -2.36, "23:00:00")]),
                 source="esignal", scraped_at=t0037)
check("Brent's 23:00:00 stamp with yesterday's change waits too",
      boards.record_opens(night, "BRN", t0037).deferred == 1)
night.add_quotes("HH", board([("Nov'26", 3.020, 0.009, "18:27:02")]),
                 source="esignal", scraped_at=t0037)
hh_capture = boards.record_opens(night, "HH", t0037)
check("Henry Hub at 00:37 is already on the new day: recorded",
      hh_capture.recorded == 1 and abs(night.sql(
          "SELECT open FROM daily_opens WHERE instrument='HH'").iloc[0, 0] - 3.011) < 1e-9)

print("\n=== a partial board never positions the curve (2026-10-02) ===")
# At 00:13 Brent's untraded back months were trustworthy and its traded
# front months were not; recording the back months alone made a 2028
# contract "Spot". The board now waits; the curve is positioned from the
# whole board, and rebuilt when a later poll adds a contract mid-board.
whole = Store(duckdb.connect(":memory:"))
t0013, t0043, t0801 = utc(2026, 10, 1, 22, 13), utc(2026, 10, 1, 22, 43), utc(2026, 10, 2, 8, 1)
whole.add_quotes("BRN", board([("Dec'26", 102.31, -3.40, "19:59:00"),   # yesterday's change
                                ("Jan'27", 98.43, -2.10, "19:59:00"),
                                ("Jan'28", 82.43, None, "13:00:00")]),
                 source="esignal", scraped_at=t0013)
capture = boards.record_opens(whole, "BRN", t0013)
check("00:13: nothing recorded while the front shows yesterday's change",
      capture.recorded == 0 and capture.deferred == 2)
whole.add_quotes("BRN", board([("Dec'26", 102.31, None, "13:00:00"),
                                ("Jan'27", 98.43, None, "13:00:00"),
                                ("Jan'28", 82.43, None, "13:00:00")]),
                 source="esignal", scraped_at=t0043)
boards.record_opens(whole, "BRN", t0043)
whole.derive_curve_history("BRN")
check("00:43: the whole board, so Spot is Dec'26 (102.31), not Jan'28",
      whole.sql("SELECT last FROM curve_history WHERE instrument='BRN' AND maturity_rank=0"
                ).iloc[0, 0] == 102.31)
# 08:01: eSignal re-lists the expired Nov'26 at its last settlement, no time.
whole.add_quotes("BRN", board([("Nov'26", 103.53, None, "--"),
                                ("Dec'26", 99.10, -3.21, "08:00:10"),
                                ("Jan'27", 98.43, None, "13:00:00"),
                                ("Jan'28", 82.43, None, "13:00:00")]),
                 source="esignal", scraped_at=t0801)
capture = boards.record_opens(whole, "BRN", t0801)
check("a priced row with no trade time is a dead re-listing: not recorded",
      capture.recorded == 0 and whole.sql(
          "SELECT count(*) FROM daily_opens WHERE contract_month = '2026-11-01'").iloc[0, 0] == 0)
whole.add_quotes("BRN", board([("Nov'26", 103.53, None, "13:00:00"),
                                ("Dec'26", 99.10, -3.21, "08:00:10")]),
                 source="esignal", scraped_at=utc(2026, 10, 2, 8, 16))
capture = boards.record_opens(whole, "BRN", utc(2026, 10, 2, 8, 16))
check("... nor one with the untraded stamp that appears ahead of the day's front",
      capture.ignored == 1 and capture.recorded == 0)

poll_store = Store(duckdb.connect(":memory:"))


class FakeBoards:
    def __init__(self):
        self.boards = {}

    def fetch(self, url):
        return self.boards[url].copy()


fake = FakeBoards()
brn_url = INSTRUMENTS_BY_KEY["BRN"].url
fake.boards[brn_url] = board([("Dec'26", 102.31, None, "13:00:00"),
                              ("Feb'27", 95.38, None, "13:00:00")])
poll_dir = TMP / "midboard"
boards.poll_boards(poll_store, instruments=[INSTRUMENTS_BY_KEY["BRN"]],
                   connectors={"esignal": fake}, now=utc(2026, 10, 2, 7, 1), directory=poll_dir)
fake.boards[brn_url] = board([("Dec'26", 102.31, None, "13:00:00"),
                              ("Jan'27", 98.43, None, "13:00:00"),    # priced only now
                              ("Feb'27", 95.38, None, "13:00:00")])
boards.poll_boards(poll_store, instruments=[INSTRUMENTS_BY_KEY["BRN"]],
                   connectors={"esignal": fake}, now=utc(2026, 10, 2, 7, 16), directory=poll_dir)
check("a contract priced later sits mid-board: the day's curve is re-positioned",
      poll_store.sql("SELECT last FROM curve_history WHERE instrument='BRN' "
                     "ORDER BY maturity_rank")["last"].tolist() == [102.31, 98.43, 95.38])
check("... and the day's row of the curve file rewritten to match",
      curve_files.read(poll_dir / "BRNFutureCurves.csv")["last"].tolist()
      == [102.31, 98.43, 95.38])

print("\n=== repairing a day recorded the old way ===")
broken = Store(duckdb.connect(":memory:"))
for at, rows in ((t0037, [("Oct'26", 137.30, -0.60, "22:00:00"), ("Jan'27", 136.45, None, "22:00:00")]),
                 (t0148, [("Oct'26", 137.30, None, "22:00:00"), ("Jan'27", 136.45, None, "22:00:00")])):
    broken.add_quotes("API2", board(rows), source="esignal", scraped_at=at)
broken.add_quotes("NEWC", board([("Oct'26", 145.20, -1.15, "22:00:00")]),
                  source="esignal", scraped_at=t0037)
# What the old rule recorded at 00:37: last - yesterday's change.
broken.conn.execute("""INSERT INTO daily_opens VALUES
    ('API2', '2026-09-30', '2026-10-01', 'T Oct''26', 137.90, 137.30, -0.60, '2026-09-29 22:37:00'),
    ('API2', '2026-09-30', '2027-01-01', 'T Jan''27', 136.45, 136.45, NULL, '2026-09-29 22:37:00'),
    ('NEWC', '2026-09-30', '2026-10-01', 'T Oct''26', 146.35, 145.20, -1.15, '2026-09-29 22:37:00')""")
broken.derive_curve_history()
repair_dir = TMP / "repair"
curve_files.write("API2", boards.opens_frame(broken, "API2"), repair_dir)
fixed = boards.repair_opens(broken, date(2026, 9, 30), directory=repair_dir)
check("the wrong open is corrected by replaying the day's polls",
      fixed.get("API2") == [(date(2026, 10, 1), 137.90, 137.30)], str(fixed.get("API2")))
check("a wrong open with no trustworthy reading at all is removed, not kept",
      fixed.get("NEWC") == [(date(2026, 10, 1), 146.35, None)]
      and broken.sql("SELECT count(*) FROM daily_opens WHERE instrument='NEWC'").iloc[0, 0] == 0,
      str(fixed.get("NEWC")))
check("the day's curve points are rebuilt",
      broken.sql("SELECT last FROM curve_history WHERE instrument='API2' "
                 "ORDER BY maturity_rank")["last"].tolist() == [137.30, 136.45])
check("and the curve file's row corrected",
      curve_files.read(repair_dir / "API2FutureCurves.csv")["last"].tolist()
      == [137.30, 136.45])
check("a second repair finds nothing",
      boards.repair_opens(broken, date(2026, 9, 30), directory=repair_dir) == {})

# 2026-10-02: every open right, the curve positioned from a partial board.
shifted = Store(duckdb.connect(":memory:"))
for at, rows in ((t0013, [("Dec'26", 102.31, -3.40, "19:59:00"), ("Jan'28", 82.43, None, "13:00:00")]),
                 (t0043, [("Dec'26", 102.31, None, "13:00:00"), ("Jan'28", 82.43, None, "13:00:00")])):
    shifted.add_quotes("BRN", board(rows), source="esignal", scraped_at=at)
shifted.conn.execute("""INSERT INTO daily_opens VALUES
    ('BRN', '2026-10-02', '2028-01-01', 'T Jan''28', 82.43, 82.43, NULL, '2026-10-01 22:13:00'),
    ('BRN', '2026-10-02', '2026-12-01', 'T Dec''26', 102.31, 102.31, NULL, '2026-10-01 22:43:00')""")
shifted.conn.execute("""INSERT INTO curve_history VALUES
    ('BRN', '2026-10-02', 'Spot', 0, 82.43, 'esignal_board')""")
shifted_dir = TMP / "shifted"
curve_files.write("BRN", pd.DataFrame(
    {"date": [pd.Timestamp("2026-10-02")] * 3, "maturity_rank": [0, 1, 2],
     "last": [82.43, 99.0, 98.0]}), shifted_dir)
dry = boards.repair_opens(shifted, date(2026, 10, 2), directory=shifted_dir, dry_run=True)
check("a curve misplaced with every open right is found",
      dry.get("BRN") and dry["BRN"][0][0] == "positions", str(dry))
check("... and a dry run changes nothing",
      shifted.sql("SELECT last FROM curve_history WHERE instrument='BRN'").iloc[0, 0] == 82.43)
boards.repair_opens(shifted, date(2026, 10, 2), directory=shifted_dir)
check("repaired: Spot is Dec'26 again",
      shifted.sql("SELECT last FROM curve_history WHERE instrument='BRN' "
                  "ORDER BY maturity_rank")["last"].tolist() == [102.31, 82.43])
check("and the curve file's row is exactly the record - the surplus cell blanked",
      curve_files.read(shifted_dir / "BRNFutureCurves.csv")["last"].tolist()
      == [102.31, 82.43])


print("\n=== curve points derived from opens ===")
added = store.derive_curve_history()
curve = store.sql("SELECT maturity_rank, maturity, last FROM curve_history "
                  "WHERE instrument='API4' ORDER BY maturity_rank")
check("ranks by position, Spot first",
      list(curve["maturity"]) == ["Spot", "Month+1", "Month+2", "Month+3"],
      str(list(curve["maturity"])))
check("values are the opens", curve["last"].tolist() == [124.30, 124.15, 123.5, 123.8])
store.conn.execute("DELETE FROM curve_history")
store.add_curve_history("API4", pd.DataFrame({
    "date": [date(2026, 9, 29)], "maturity": ["Spot"], "maturity_rank": [0],
    "last": [999.0]}), source="excel_curves")
store.derive_curve_history()
check("an archive point is never overwritten",
      store.sql("SELECT last FROM curve_history WHERE maturity_rank=0").iloc[0, 0] == 999.0)

print("\n=== workbook writing ===")
book = TMP / "XFutureCurves.xlsx"
frame = pd.DataFrame({"date": [date(2026, 9, 29)] * 3, "maturity_rank": [0, 1, 2],
                      "last": [124.30, 124.15, 123.5]})
result = merge_future_curve_workbook(book, frame)
check("creates the workbook", result["written"] and book.exists())
sheet = openpyxl.load_workbook(book).active
check("archive layout: header, labels",
      (sheet["A1"].value, sheet["A2"].value, sheet["A3"].value)
      == ("Contract Relative", "Spot", "Month+1"))
check("dates are real Excel dates", isinstance(sheet["B1"].value, datetime))
back = load_future_curve_history(book)
check("reads back through the archive's own loader",
      back["last"].tolist() == [124.30, 124.15, 123.5]
      and list(back["maturity_rank"]) == [0, 1, 2])

again = merge_future_curve_workbook(book, frame)
check("an identical merge does not rewrite", not again["written"] and again["new_points"] == 0)

deeper = pd.DataFrame({"date": [date(2026, 9, 30)] * 5, "maturity_rank": range(5),
                       "last": [125.0, 124.9, 124.8, 124.7, 124.6]})
result = merge_future_curve_workbook(book, deeper)
back = load_future_curve_history(book)
check("a new day is added as a column", result["new_dates"] == 1
      and back["date"].nunique() == 2)
check("rows extend for a deeper curve", back["maturity_rank"].max() == 4)

earlier = pd.DataFrame({"date": [date(2026, 9, 28)], "maturity_rank": [0], "last": [123.0]})
merge_future_curve_workbook(book, earlier)
header = [c.value for c in openpyxl.load_workbook(book).active[1]][1:]
check("date columns stay in order", header == sorted(header), str(header))

clash = pd.DataFrame({"date": [date(2026, 9, 29)], "maturity_rank": [0], "last": [1.0]})
result = merge_future_curve_workbook(book, clash)
check("an existing value is never overwritten",
      result["conflicts"] == 1 and not result["written"]
      and load_future_curve_history(book).query("maturity_rank == 0")["last"].min() == 123.0)

with open(book, "rb"):
    result = merge_future_curve_workbook(book, pd.DataFrame({
        "date": [date(2026, 10, 1)], "maturity_rank": [0], "last": [126.0]}))
check("a workbook held open elsewhere is reported, not raised",
      result["locked"] and not result["written"])
check("and nothing half-written is left behind",
      not list(TMP.glob(".*writing*")))
retry = merge_future_curve_workbook(book, pd.DataFrame({
    "date": [date(2026, 10, 1)], "maturity_rank": [0], "last": [126.0]}))
check("the next attempt writes it", retry["written"])

foreign = TMP / "HandMadeFutureCurves.xlsx"
pd.DataFrame([["Contract Relative", datetime(2026, 9, 29)], ["Front", 1.0]]).to_excel(
    foreign, header=False, index=False)
result = merge_future_curve_workbook(foreign, frame)
check("a workbook with other labels is refused, not rewritten",
      result["error"] and not result["written"])

gap = TMP / "GapFutureCurves.xlsx"
merge_future_curve_workbook(gap, frame)
book_ = openpyxl.load_workbook(gap)
book_.active.insert_rows(3)                  # a blank row, as a paste might leave
book_.save(gap)
result = merge_future_curve_workbook(gap, deeper)
check("a blank row pasted into a workbook is refused with a reason, not a crash",
      result["error"] and "unrecognised" in result["error"] and not result["written"])

seeded = TMP / "SeededFutureCurves.xlsx"
history = pd.DataFrame({"date": [date(2015, 1, 1), date(2015, 1, 2), date(2026, 9, 29)],
                        "maturity_rank": [0, 0, 0], "last": [62.9, 63.0, 124.3]})
merge_future_curve_workbook(seeded, frame)          # today's capture first
result = merge_future_curve_workbook(seeded, history)
check("history merged in behind today's capture: added, no conflict",
      result["new_dates"] == 2 and result["conflicts"] == 0 and result["written"])
header = [c.value.date() for c in openpyxl.load_workbook(seeded).active[1][1:]]
check("and the columns come out in date order",
      header == [date(2015, 1, 1), date(2015, 1, 2), date(2026, 9, 29)], str(header))

print("\n=== a full poll, twice, then an evening one ===")
connector = FakeConnector()
api4, brn, hh = (INSTRUMENTS_BY_KEY[k] for k in ("API4", "BRN", "HH"))
connector.boards[api4.url] = board([("Oct'26", 124.30, None), ("Nov'26", 124.15, None)])
connector.boards[brn.url] = board([("Nov'26", 103.88, -1.40), ("Dec'26", 96.55, -1.28),
                                   ("Jan'27", 94.0, None)])
connector.boards[hh.url] = ConnectionError("down")
out = TMP / "esignal"
store = Store(duckdb.connect(":memory:"))
poll = boards.poll_boards(store, [api4, brn, hh], {"esignal": connector},
                          now=utc(2026, 9, 29, 8, 0), directory=out)
check("fetched boards stored", set(poll.boards) == {"API4", "BRN"})
check("a failed board is reported", "HH" in poll.failures)
check("opens recorded", poll.opens["BRN"].recorded == 3)
brn_book = curve_files.read(out / "BRNFutureCurves.csv")
check("BRN curve file holds last - change, a row for the day",
      brn_book["last"].round(2).tolist() == [105.28, 97.83, 94.0]
      and brn_book["date"].nunique() == 1,
      str(brn_book["last"].round(2).tolist()))
check("no curve file for the failed board", not (out / "HHFutureCurves.csv").exists())
check("no xlsx written any more", not list(out.glob("*.xlsx")))
check("summary reads", "opens captured for 2" in poll.summary(), poll.summary())

connector.boards[brn.url] = board([("Nov'26", 104.50, -0.78), ("Dec'26", 97.10, -0.73),
                                   ("Jan'27", 94.0, None)])
second = boards.poll_boards(store, [api4, brn], {"esignal": connector},
                            now=utc(2026, 9, 29, 8, 15), directory=out)
check("second poll changes no curve file",
      not any(r.get("written") for r in second.exports.values()))
check("second poll confirms the opens", second.opens["BRN"].confirmed == 3
      and second.opens["BRN"].discrepancies == 0)

view = boards.intraday(store, "BRN", date(2026, 9, 29))
front = view.table.iloc[0]
check("intraday: two polls today", view.polls == 2)
check("intraday: move against the captured open",
      front["open_source"] == "captured" and round(front["open"], 2) == 105.28
      and round(front["move"], 2) == -0.78, f"{front['open']} {front['move']}")
check("intraday: one path point per poll",
      len(view.path[view.path["contract_month"] == front["contract_month"]]) == 2)
check("intraday: times are Zurich wall clock",
      view.path["local_time"].iloc[0].hour == 10, str(view.path["local_time"].iloc[0]))

evening = boards.poll_boards(store, [api4], {"esignal": connector},
                             now=utc(2026, 9, 29, 19, 0), directory=out)
check("evening poll still snapshots the board", evening.quotes_added > 0)
check("but records no open, and says why",
      evening.opens["API4"].recorded == 0 and "not captured" in evening.summary(),
      evening.summary())

cold = Store(duckdb.connect(":memory:"))
boards.poll_boards(cold, [brn], {"esignal": connector},
                   now=utc(2026, 9, 29, 19, 0), directory=TMP / "cold")
late = boards.intraday(cold, "BRN", date(2026, 9, 29))
check("opened only in the evening: the open is marked as from the board",
      set(late.table["open_source"]) == {"board"})

print("\n=== a contract that expires overnight is not today's Spot (JKM, 2026-12-18) ===")
OLD = [("Oct'26", 26.189, None), ("Nov'26", 20.93, None), ("Dec'26", 20.37, None)]


def overnight(polls, folder):
    """Poll BRN on 1 Oct at these (hour, minute) UTC with these boards."""
    fake_, st = FakeConnector(), Store(duckdb.connect(":memory:"))
    results = []
    for (h, m), rows in polls:
        day_ = 30 if h >= 22 else 1
        fake_.boards[brn.url] = board(rows)
        results.append(boards.poll_boards(
            st, [brn], {"esignal": fake_}, directory=TMP / folder,
            now=utc(2026, 9 if day_ == 30 else 10, day_, h, m)))
    curve = st.sql("SELECT last FROM curve_history WHERE date = DATE '2026-10-01' "
                   "ORDER BY maturity_rank")["last"].tolist()
    path_ = TMP / folder / "BRNFutureCurves.csv"
    last_row = path_.read_text().strip().splitlines()[-1].split(",")[1:]
    return st, results, curve, [float(v) for v in last_row if v]


st, res, curve, row = overnight([((22, 15), OLD), ((0, 0), OLD[1:]), ((0, 15), OLD[1:])], "r1")
check("two boards without the old front are not yet a roll", curve == [26.189, 20.93, 20.37])
st, res, curve, row = overnight([((22, 15), OLD), ((0, 0), OLD[1:]), ((0, 15), OLD[1:]),
                                 ((0, 30), OLD[1:])], "r2")
check("the third takes it out: Spot is the live front", curve == [20.93, 20.37], str(curve))
check("the day's row in the curve file is rewritten to match", row == curve, str(row))
check("the poll says so", "front rolled: BRN" in res[-1].summary(), res[-1].summary())
check("a repair replays to the same answer",
      boards.repair_opens(st, date(2026, 10, 1), write_workbooks=False, dry_run=True) == {})
st, res, curve, row = overnight([((22, 15), OLD), ((0, 0), OLD[1:]), ((0, 15), OLD),
                                 ((0, 30), OLD[1:]), ((0, 45), OLD[1:])], "r3")
check("a board that only dropped it for a moment is not a roll", curve == [26.189, 20.93, 20.37])
st, res, curve, row = overnight([((5, 0), OLD)] + [((9, m), OLD[1:]) for m in (0, 5, 10, 15)], "r4")
check("delisted during the day: it was that morning's Spot, and stays",
      curve == [26.189, 20.93, 20.37])

print("\n=== nothing at the weekend: Saturday 00:00 to Monday 00:00 Zurich ===")
# 2026-10-03: a launch at 00:14 on Saturday stored 1,253 snapshots of
# Friday's close. The markets do not quote at the weekend; nothing is
# fetched or written then.
calls = []


class CountingConnector:
    def fetch(self, url):
        calls.append(url)
        return board([("Dec'26", 102.31, -0.40, "21:58:00"), ("Jan'27", 98.43, None)])


counting = {"esignal": CountingConnector()}
weekend = Store(duckdb.connect(":memory:"))
for label, stamp in (("Saturday 00:00", utc(2026, 10, 2, 22, 0)),
                     ("Saturday 00:14, the 2026-10-03 launch", utc(2026, 10, 2, 22, 14)),
                     ("Sunday 23:59", utc(2026, 10, 4, 21, 59))):
    result = boards.poll_boards(weekend, [brn], counting, now=stamp, directory=TMP / "weekend")
    check(f"{label}: closed - nothing fetched, nothing stored",
          result.closed and not calls and weekend.count("quotes") == 0
          and weekend.count("daily_opens") == 0, result.summary())
check("the status says so", "weekend" in result.summary() and "Monday 00:00" in result.summary(),
      result.summary())
check("no workbook is touched", not (TMP / "weekend").exists())
friday = boards.poll_boards(weekend, [brn], counting, now=utc(2026, 10, 2, 21, 59),
                            directory=TMP / "weekend")
check("Friday 23:59 still polls", not friday.closed and calls == [brn.url]
      and weekend.count("quotes") == 2)
monday = boards.poll_boards(weekend, [brn], counting, now=utc(2026, 10, 4, 22, 0),
                            directory=TMP / "weekend")
check("Monday 00:00 polls again", not monday.closed and len(calls) == 2)
check("in winter time too: Saturday 00:30 CET is Friday 23:30 UTC",
      boards.market_closed(utc(2026, 11, 6, 23, 30))
      and not boards.market_closed(utc(2026, 11, 6, 22, 59)))
check("the screens' day: Friday at the weekend, today otherwise",
      boards.market_day(utc(2026, 10, 3, 10, 0)) == date(2026, 10, 2)
      and boards.market_day(utc(2026, 10, 4, 21, 59)) == date(2026, 10, 2)
      and boards.market_day(utc(2026, 10, 4, 22, 0)) == date(2026, 10, 5))
friday_only = Store(duckdb.connect(":memory:"))
calls.clear()
boards.poll_boards(friday_only, [brn], counting, now=utc(2026, 10, 2, 14, 0),
                   directory=TMP / "friday")
real_now = boards.now_utc
boards.now_utc = lambda: utc(2026, 10, 3, 10, 0)        # Saturday noon
try:
    moves = boards.latest_moves(friday_only)
    view = boards.intraday(friday_only, "BRN")
finally:
    boards.now_utc = real_now
check("at the weekend MON's Last and DAY show Friday's session, not an empty Saturday",
      "BRN" in moves and view.day == date(2026, 10, 2) and view.polls == 1,
      f"{sorted(moves)} {view.day}")

print("\n" + "=" * 60)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
for name in FAIL:
    print("  FAILED:", name)
sys.exit(1 if FAIL else 0)
