"""The Bloomberg backfill and the curve files it feeds - no Terminal, no network.

Settlements are written straight into a scratch copy of the raw store;
the Terminal itself is stood in for where a pull is tested.

    python tests/test_bloomberg.py
"""
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import duckdb
import pandas as pd

from finalterminal.data import bloomberg as bb
from finalterminal.data import curve_files, migrate
from finalterminal.data.store import Store

PASS, FAIL = [], []
TMP = Path(tempfile.mkdtemp(prefix="commodex_bloomberg_"))


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}"
          + (f"   {detail}" if detail else ""))


def settle(raw, security, rows):
    raw.register("_r", pd.DataFrame({"security": security,
                                     "date": [pd.Timestamp(d).date() for d, _ in rows],
                                     "value": [v for _, v in rows]}))
    raw.execute("INSERT INTO settles SELECT * FROM _r")
    raw.unregister("_r")


print("\n=== the series ===")
check("Spot is generic 1, Month+N generic N+1", bb.SPECS["API4"].securities()[:3]
      == ["XO1 Comdty", "XO2 Comdty", "XO3 Comdty"])
check("the grains keep Bloomberg's space", bb.SPECS["ZC"].securities()[0] == "C 1 Comdty")
check("as deep as the board", len(bb.SPECS["API4"].securities()) == 63
      and len(bb.SPECS["HH"].securities()) == 146)
check("coal comes first", bb.ORDER[:3] == ["API4", "API2", "NEWC"])
check("every key is in the order", set(bb.ORDER) == set(bb.SPECS))

print("\n=== settlements become opens ===")
raw = bb.open_raw(TMP / "raw.duckdb")
days = ["2026-10-08", "2026-10-09", "2026-10-12", "2026-10-13"]   # a weekend between
settle(raw, "XO1 Comdty", list(zip(days, [120.0, 121.0, 122.0, 123.0])))
settle(raw, "XO2 Comdty", list(zip(days, [119.0, 120.0, 121.0, 122.0])))
settle(raw, "XO3 Comdty", [("2026-10-09", 118.0), ("2026-10-12", 119.5)])
curve = bb.curve_history(raw, "API4")
on = {d.strftime("%Y-%m-%d"): g.set_index("maturity_rank")["last"].to_dict()
      for d, g in curve.groupby("date")}
check("a settlement is filed under the market's next trading day",
      on["2026-10-09"] == {0: 120.0, 1: 119.0})
check("Friday's settlement is Monday's open, not Saturday's", on["2026-10-12"][0] == 121.0
      and "2026-10-10" not in on)
check("a deep generic missing a day leaves a gap, not a shift",
      on["2026-10-12"] == {0: 121.0, 1: 120.0, 2: 118.0} and 2 not in on["2026-10-09"])
check("the last settlement waits for eSignal: no row for the day after it",
      max(on) == "2026-10-13" and on["2026-10-13"][0] == 122.0)

print("\n=== globalCOAL Richards Bay: the quarterly's two generics only ===")
check("QRB1 is the quarterly's Spot, QRB2 the next quarter",
      bb.SPECS["GCRBQ"].securities() == ["QRB1 Comdty", "QRB2 Comdty"])
check("no history is made up for the monthly and yearly boards, which have no generics",
      "GCRB" not in bb.SPECS and "GCRBY" not in bb.SPECS)

print("\n=== a pull: resumable, stops at the limit ===")


class FakeSession:
    def stop(self):
        pass


answers = {"BV1 Comdty": pd.DataFrame({"date": [datetime(2026, 10, 1)], "value": [122.25]}),
           "BV2 Comdty": pd.DataFrame({"date": [datetime(2026, 10, 1)], "value": [116.38]})}
asked = []


def fake_request(blpapi, session, securities, end, start=bb.START):
    asked.append(list(securities))
    if "BV3 Comdty" in securities and limit_on:
        raise bb.BloombergLimit("LIMIT: Daily capacity reached")
    return {s: (answers[s], None) if s in answers else (None, "BAD_SEC: Unknown/Invalid Security")
            for s in securities}


limit_on = True
real_request, real_batch = bb._request, bb.BATCH
bb._request, bb.BATCH = fake_request, 2
try:
    first = bb.pull(["API4Y"], raw=raw, progress=lambda m: None,
                    session_factory=lambda: (None, FakeSession()))
    check("stops at Bloomberg's limit, saying so", first.stopped is not None
          and "capacity" in first.stopped, str(first.stopped))
    check("... keeping what came before it", first.fetched == {"BV1 Comdty": 1, "BV2 Comdty": 1}
          and len(bb.series(raw, ["BV1 Comdty"])) == 1)
    limit_on, asked[:] = False, []
    second = bb.pull(["API4Y"], raw=raw, progress=lambda m: None,
                     session_factory=lambda: (None, FakeSession()))
    check("a second pull asks only for what is missing",
          asked == [["BV3 Comdty", "BV4 Comdty"], ["BV5 Comdty"]] and second.skipped == 2,
          str(asked))
    check("a series Bloomberg does not have is recorded, not asked again",
          "BV3 Comdty" in second.missing and second.stopped is None)
    asked[:] = []
    bb.pull(["API4Y"], raw=raw, progress=lambda m: None,
            session_factory=lambda: (None, FakeSession()))
    check("... so a third pull asks for nothing", asked == [])
finally:
    bb._request, bb.BATCH = real_request, real_batch

print("\n=== into the store: Bloomberg replaces the archive, not the eSignal days ===")
store = Store(duckdb.connect(":memory:"))
store.add_curve_history("API4", pd.DataFrame({
    "date": pd.to_datetime(["2026-10-09", "2026-10-12"]), "maturity": "Spot",
    "maturity_rank": 0, "last": [120.0, 121.5]}), source="excel_curves")
store.add_curve_history("API4", pd.DataFrame({
    "date": pd.to_datetime(["2026-10-13"]), "maturity": "Spot",
    "maturity_rank": 0, "last": [122.0]}), source="esignal_board")
files = TMP / "curves"
loaded = bb.load(store, ["API4"], raw=raw, directory=files, progress=lambda m: None)["API4"]
check("Bloomberg stores every point but the eSignal day's (8 - 1)", loaded["added"] == 7,
      str(loaded["added"]))
check("where the archive differs, Bloomberg's value replaces it (Scott: 'I trust it')",
      store.sql("SELECT last, source FROM curve_history WHERE instrument='API4' "
                "AND date='2026-10-12' AND maturity_rank=0").iloc[0].tolist() == [121.0, "bloomberg"]
      and loaded["replaced"] == 1)
check("the eSignal day keeps its own point",
      store.sql("SELECT source FROM curve_history WHERE instrument='API4' "
                "AND date='2026-10-13' AND maturity_rank=0").iloc[0, 0] == "esignal_board")
report = loaded["compare"]
check("and every overlap is reported by source, with the worst difference",
      report["excel_curves"][:2] == (2, 1) and abs(report["excel_curves"][2] - 0.5) < 1e-9
      and report["esignal_board"][:2] == (1, 1), str(report))
check("a re-load adds nothing", bb.load(store, ["API4"], raw=raw, directory=files,
                                        progress=lambda m: None)["API4"]["added"] == 0)

print("\n=== the curve file ===")
path = files / "API4FutureCurves.csv"
text = path.read_text().splitlines()
check("the workbook on its side: date, Spot, Month+1 ...",
      text[0] == "date,Spot,Month+1,Month+2", text[0])
check("one row a day, oldest first", [t.split(",")[0] for t in text[1:]]
      == ["2026-10-09", "2026-10-12", "2026-10-13"])
check("a gap is an empty cell", text[1] == "2026-10-09,120,119,", text[1])
check("pandas reads it in one line",
      list(pd.read_csv(path, index_col="date", parse_dates=True).columns)
      == ["Spot", "Month+1", "Month+2"])
back = curve_files.read(path)
check("and it reads back to the store's points",
      len(back) == store.count("curve_history"))

store.add_curve_history("API4", pd.DataFrame({
    "date": pd.to_datetime(["2026-10-14"] * 2), "maturity": ["Spot", "Month+1"],
    "maturity_rank": [0, 1], "last": [124.0, 123.0]}), source="esignal_board")
size = path.stat().st_size
result = curve_files.sync(store, "API4", files)
check("a new eSignal day is appended - one line, no rewrite",
      result["appended"] == 1 and not result["rewritten"]
      and path.read_text().splitlines()[-1] == "2026-10-14,124,123,"
      and path.stat().st_size > size)
check("a poll with nothing new writes nothing", not curve_files.sync(store, "API4", files)["written"])

store.conn.execute("UPDATE curve_history SET last = 124.5 WHERE instrument='API4' "
                   "AND date='2026-10-14' AND maturity_rank=0")
result = curve_files.sync(store, "API4", files, day=date(2026, 10, 14))
check("a day changed later in the day is rewritten in place",
      result["rewritten"] and path.read_text().splitlines()[-1] == "2026-10-14,124.5,123,"
      and len(path.read_text().splitlines()) == 5)

store.add_curve_history("API4", pd.DataFrame({
    "date": pd.to_datetime(["2026-10-15"] * 4), "maturity": ["Spot", "Month+1", "Month+2", "Month+3"],
    "maturity_rank": [0, 1, 2, 3], "last": [125.0, 124.0, 123.0, 122.0]}), source="esignal_board")
real_upsert = curve_files.upsert


def locked(*args, **kwargs):
    raise PermissionError("in use by Excel")


curve_files.upsert = locked
try:
    result = curve_files.sync(store, "API4", files)
finally:
    curve_files.upsert = real_upsert
check("a file open in Excel is reported, not fatal", result["locked"] and not result["written"])
result = curve_files.sync(store, "API4", files)
lines = path.read_text().splitlines()
check("the next poll catches up - and a deeper board widens the header",
      result["rewritten"] and lines[0] == "date,Spot,Month+1,Month+2,Month+3"
      and lines[-1] == "2026-10-15,125,124,123,122", lines[-1])

print("\n=== a new computer: the store rebuilt from the files ===")
fresh = Store(duckdb.connect(":memory:"))
real_dir = migrate.CURVES_DIR if hasattr(migrate, "CURVES_DIR") else None
import finalterminal.core.config as config
saved = config.CURVES_DIR
config.CURVES_DIR = files
try:
    added = migrate.migrate_curve_files(fresh, verbose=False)
finally:
    config.CURVES_DIR = saved
check("migrate fills the store from the curve files", added == {"API4": store.count("curve_history")}
      and fresh.count("curve_history") == store.count("curve_history"), str(added))

print("\n=== the coal archive re-synced keeps Bloomberg's points ===")
archive = pd.DataFrame({"date": pd.to_datetime(["2026-10-09", "2026-10-12"]), "maturity": "Spot",
                        "maturity_rank": 0, "last": [120.0, 121.5]})
store.sync_curve_history("API4", archive, source="excel_curves")
check("re-loading the archive cannot put its old value back",
      store.sql("SELECT last, source FROM curve_history WHERE instrument='API4' "
                "AND date='2026-10-12' AND maturity_rank=0").iloc[0].tolist() == [121.0, "bloomberg"])
check("and Bloomberg's other points on archive days survive it",
      store.sql("SELECT count(*) FROM curve_history WHERE instrument='API4' AND source='bloomberg' "
                "AND date='2026-10-09'").iloc[0, 0] == 2)
older = pd.DataFrame({"date": pd.to_datetime(["2026-10-08"]), "maturity": "Spot",
                      "maturity_rank": 0, "last": [119.0]})
store.sync_curve_history("API4", pd.concat([archive, older]), source="excel_curves")
check("while a day Bloomberg lacks is still the archive's to write",
      store.sql("SELECT source FROM curve_history WHERE instrument='API4' "
                "AND date='2026-10-08'").iloc[0, 0] == "excel_curves")
check("while board points the archive covers are still replaced",
      store.sql("SELECT count(*) FROM curve_history WHERE source='esignal_board' "
                "AND date <= '2026-10-12'").iloc[0, 0] == 0)

raw.close()
print("\n" + "=" * 60)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
for name in FAIL:
    print("  FAILED:", name)
sys.exit(1 if FAIL else 0)
