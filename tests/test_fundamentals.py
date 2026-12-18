"""Fundamentals: EU gas storage from GIE AGSI+, drawn like a price.

No network: the API is a fake session, the portal's export is a workbook
built here, stores are in-memory DuckDB. The overview is checked on a
synthetic series whose every value is known (50 + 0.1 per calendar day
+ 1 per year since 2020), so each pp difference is exact.

    python tests/test_fundamentals.py
"""
import os
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

import duckdb
import numpy as np
import pandas as pd

from finalterminal.core.command import FUNCTIONS, parse
from finalterminal.core.fundamentals import (
    FUNDAMENTALS,
    FUNDAMENTALS_BY_KEY,
    field_from_args,
    resolve_fundamental,
)
from finalterminal.core.symbols import INSTRUMENTS, resolve
from finalterminal.core.tenor import parse_tenor_token
from finalterminal.fundamentals import gie
from finalterminal.fundamentals.service import (
    RegionMismatchError,
    import_workbook,
    region_snapshot,
    storage_overview,
    sync_storage,
)
from finalterminal.fundamentals.store import FundamentalsStore
from finalterminal.fundamentals.view import FundamentalView

PASS, FAIL = [], []
TMP = Path(tempfile.mkdtemp(prefix="commodex_fund_"))


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}"
          + (f"   {detail}" if detail else ""))


def memory_store() -> FundamentalsStore:
    return FundamentalsStore(duckdb.connect(":memory:"))


# --- registry and grammar -----------------------------------------------------------
print("\n=== registry ===")
aliases = [a.upper() for f in FUNDAMENTALS for a in (f.key, *f.aliases)]
check("no alias names two series", len(aliases) == len(set(aliases)))
check("none shadows an instrument", not [a for a in aliases if resolve(a) is not None])
function_words = {w for c, al in FUNCTIONS.items() for w in (c, *al)}
check("none is a function word", not (set(aliases) & function_words))
from finalterminal.equities.command import parse_equity
claimed = [a for a in aliases if parse_equity(f"{a} SEAS") is not None]
check("none is claimed by the equity router", not claimed, str(claimed))
eu = FUNDAMENTALS_BY_KEY["EUSTOR"]
from finalterminal.core.fundamentals import DATASETS
from finalterminal.desktop.panels import HistoryPanel, SeasonalityPanel
chart_words = set(HistoryPanel.CHART_TOKENS) | set(SeasonalityPanel.MODE_TOKENS)
for code, dataset in DATASETS.items():
    tokens = [t for f in dataset.fields for t in (f.code, *f.aliases)]
    check(f"{code}: field tokens clash with no chart / view / tenor token (W is weekly)",
          len(tokens) == len(set(tokens)) and not (set(tokens) & chart_words)
          and not [t for t in tokens if parse_tenor_token(t) is not None]
          and not [t for t in tokens if t.isdigit()], str(set(tokens) & chart_words))
check("STORAGE and UKSTOR resolve", resolve_fundamental("storage").key == "EUSTOR"
      and resolve_fundamental("ukstor").key == "GBSTOR"
      and resolve_fundamental("GermanyStorage").key == "DESTOR")
check("default field is % full", field_from_args(eu, []).code == "FULL")
check("NET / TWH / INJECTION pick their fields",
      [field_from_args(eu, [t]).column for t in ("NET", "twh", "INJECTION")]
      == ["net_injection", "gas_in_storage", "injection"])

print("\n=== grammar ===")
cases = [
    ("EUSTOR", "HIST", ["EUSTOR"], []),
    ("EUSTOR SEAS YOY", "SEAS", ["EUSTOR"], ["YOY"]),
    ("destor hist net 5", "HIST", ["DESTOR"], ["NET", "5"]),
    ("DESTOR NET", "HIST", ["DESTOR"], ["NET"]),
    ("STORAGE SEAS", "SEAS", ["EUSTOR"], []),
    ("FUND", "FUND", [], []),
    ("ITSTOR FUND", "FUND", ["ITSTOR"], []),
    ("API4 SEAS", "SEAS", ["API4"], []),
]
for text, function, legs, args in cases:
    cmd = parse(text, current="API4")
    check(f"{text!r} -> {function} {legs} {args}",
          cmd.error is None and cmd.function == function and cmd.legs == legs
          and cmd.args == args, f"{cmd.function} {cmd.legs} {cmd.args} {cmd.error}")
check("EUSTOR CRV is refused, not drawn empty",
      "fundamental series" in (parse("EUSTOR CRV").error or ""))
check("a fundamental cannot be spread", parse("EUSTOR-DESTOR").error is not None)
check("bare SEAS stays on the fundamental on screen",
      parse("SEAS", current="EUSTOR", fallback="API4").legs == ["EUSTOR"])
cmd = parse("CRV", current="EUSTOR", fallback="API4")
check("bare CRV over EU storage falls back to the commodity",
      cmd.error is None and cmd.legs == ["API4"], f"{cmd.legs} {cmd.error}")
check("bare FUND takes no instrument", parse("FUND", current="API4").legs == [])


# --- the portal's workbook -----------------------------------------------------------
print("\n=== workbook ===")
header = ["Status", "Gas Day Start (status at 6AM  CEST)", "Gas Day End", "Gas in storage (TWh)",
          "Full (%)", "Trend (%)", "Injection (GWh/d)", "Withdrawal (GWh/d)",
          "Technical Capacity (TWh)", "Injection capacity (GWh/d)",
          "Withdrawal capacity (GWh/d)", "Contracted Capacity (TWh)", "Available Capacity (TWh)"]
rows = [  # newest first, as exported
    ["E", "2026-09-28", "2026-09-29", 807.1409, 71.33, 0.16, 2270.45, 385.5, 1131.5982,
     12256.15, 20004.33, 1038.2249, 98.8385],
    ["c", "2026-09-27", "2026-09-28", 805.2803, 71.17, 0.29, 3329.66, 81.6, 1131.5658,
     12255.89, 20004.83, "-", 100.0465],
    ["E", "2026-09-26", "2026-09-27", 802.0347, 70.88, 0.26, 3074.54, 219.9, 1131.5658,
     12255.5, 20005.51, 1037.5471, 100.0609],
]
book = TMP / "StorageData_GIE_test.xlsx"
pd.DataFrame(rows, columns=header).to_excel(book, sheet_name="Storage Data - GIE", index=False)
frame = gie.read_workbook(book)
check("three gas days, oldest first",
      list(frame["date"].dt.strftime("%m-%d")) == ["09-26", "09-27", "09-28"])
check("injection is not injection capacity",
      frame["injection"].iloc[-1] == 2270.45 and frame["injection_capacity"].iloc[-1] == 12256.15)
check("technical capacity is the working gas volume",
      frame["working_gas_volume"].iloc[-1] == 1131.5982)
check("net injection derived: 2270.45 - 385.5", abs(frame["net_injection"].iloc[-1] - 1884.95) < 1e-9)
check("'-' read as missing", pd.isna(frame["contracted_capacity"].iloc[1]))
check("status upper-cased", list(frame["status"]) == ["E", "C", "E"])
bad = TMP / "not_storage.xlsx"
pd.DataFrame({"a": [1]}).to_excel(bad, index=False)
try:
    gie.read_workbook(bad)
    check("a non-storage workbook is refused", False)
except ValueError:
    check("a non-storage workbook is refused", True)


# --- the store ----------------------------------------------------------------------------
print("\n=== store ===")
store = memory_store()
written = store.upsert("gie_storage", "EU", frame, gie.SOURCE_WORKBOOK)
check("every value stored, the missing one skipped", written == 3 * 11 - 1, str(written))
again = store.upsert("gie_storage", "EU", frame, gie.SOURCE_WORKBOOK)
check("re-importing adds nothing",
      store.conn.execute("SELECT count(*) FROM observations").fetchone()[0] == 32)
series = store.series("gie_storage", "EU", "full")
check("series reads as (date, last)", list(series.columns) == ["date", "last"]
      and list(series["last"]) == [70.88, 71.17, 71.33])
revised = frame.copy()
revised.loc[revised.index[-1], "full"] = 71.40
revised.loc[revised.index[-1], "status"] = "C"
store.upsert("gie_storage", "EU", revised.tail(1), gie.SOURCE_API)
check("a revision replaces the day", store.series("gie_storage", "EU", "full")["last"].iloc[-1] == 71.40
      and store.latest_status("gie_storage", "EU")[1] == "C")
store.upsert("gie_storage", "EU", frame, gie.SOURCE_WORKBOOK, protect=(gie.SOURCE_API,))
check("an older workbook cannot undo the API's revision",
      store.series("gie_storage", "EU", "full")["last"].iloc[-1] == 71.40)
wide = store.frame("gie_storage", "EU")
check("frame(): one row per day, every field", len(wide) == 3 and "net_injection" in wide.columns
      and wide["status"].iloc[-1] == "C")
check("last date", store.last_date("gie_storage", "EU") == date(2026, 9, 28))
t0 = datetime(2026, 9, 30, 8, 0)
store.record_sync("gie_storage", "EU", t0, ok=True, rows=5)
store.record_sync("gie_storage", "EU", t0 + timedelta(hours=4), ok=False, error="timeout")
status = store.sync_status("gie_storage")["EU"]
check("a failed sync keeps the last success and its row count",
      status["last_success"] == pd.Timestamp(t0) and status["rows"] == 5
      and status["error"] == "timeout")

print("\n=== region check ===")
germany = frame.copy()
for column in ("gas_in_storage", "working_gas_volume"):
    germany[column] = germany[column] * 0.3
germany_book = TMP / "germany.xlsx"
export = pd.DataFrame(rows, columns=header)
export["Gas in storage (TWh)"] = [r[3] * 0.3 for r in rows]
export.to_excel(germany_book, index=False)
try:
    import_workbook(store, germany_book, "EU")
    check("a Germany file loaded as EU is refused", False)
except RegionMismatchError as exc:
    check("a Germany file loaded as EU is refused", "EU" in str(exc), str(exc)[:80])
result = import_workbook(store, germany_book, "DE")
check("... and loads as DE", result.rows == 3 and store.last_date("gie_storage", "DE") == date(2026, 9, 28))
check("the same export as EU passes", import_workbook(store, book, "EU").rows == 3)


# --- the API ---------------------------------------------------------------------------
print("\n=== API client ===")


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


def api_row(day, full=50.0, status="C"):
    return {"gasDayStart": f"{day:%Y-%m-%d}", "status": status, "updatedAt": "2026-09-29 18:00:00",
            "gasInStorage": str(full * 10), "full": str(full), "trend": "0.1",
            "injection": "300", "withdrawal": "-", "workingGasVolume": "1000",
            "injectionCapacity": "900", "withdrawalCapacity": "1200",
            "contractedCapacity": "-", "availableCapacity": "-",
            "consumption": "3519", "consumptionFull": "20.1"}


class FakeSession:
    """Serves `days` per region, `per_page` at a time, like the API's paging."""

    def __init__(self, per_page=2, eu_param="continent", error=None):
        self.calls, self.per_page, self.eu_param, self.error = [], per_page, eu_param, error

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append((dict(params), dict(headers or {})))
        if self.error:
            return FakeResponse({"error": "access denied", "message": self.error, "data": []})
        if params.get("continent") and self.eu_param != "continent":
            return FakeResponse({"last_page": 0, "total": 0, "data": []})
        start = date.fromisoformat(params["from"])
        end = date.fromisoformat(params["to"])
        days = [start + timedelta(d) for d in range((end - start).days + 1)][::-1]
        pages = [days[i:i + self.per_page] for i in range(0, len(days), self.per_page)] or [[]]
        page = int(params["page"])
        return FakeResponse({"last_page": len(pages), "total": len(days),
                             "data": [api_row(d, 40 + d.day) for d in pages[page - 1]]})


session = FakeSession(per_page=2)
client = gie.AgsiClient("secret-key", session=session, pause=0)
got = client.storage("DE", date(2026, 9, 1), date(2026, 9, 5))
check("pages followed to the last one: 5 days in 3 calls",
      len(got) == 5 and len(session.calls) == 3, f"{len(got)} rows, {len(session.calls)} calls")
check("the key goes in the x-key header", all(h.get("x-key") == "secret-key" for _, h in session.calls))
check("a country is asked by country=", all(p.get("country") == "DE" for p, _ in session.calls))
check("API rows parsed: '-' missing, net = injection - withdrawal (missing)",
      got["full"].iloc[0] == 41.0 and pd.isna(got["withdrawal"].iloc[0])
      and pd.isna(got["net_injection"].iloc[0]) and got["consumption_full"].iloc[0] == 20.1)
session = FakeSession(eu_param="type")
gie.AgsiClient("k", session=session, pause=0).storage("EU", date(2026, 9, 1), date(2026, 9, 2))
check("EU: continent=EU first, type=eu if that is empty",
      session.calls[0][0].get("continent") == "EU" and session.calls[-1][0].get("type") == "eu")
try:
    gie.AgsiClient("bad", session=FakeSession(error="Invalid or missing API key"),
                   pause=0).storage("DE", date(2026, 9, 1), date(2026, 9, 2))
    check("a refused key raises at once", False)
except gie.AgsiKeyError as exc:
    check("a refused key raises at once", "API key" in str(exc))
echo = FakeSession(error="API key: secret-key-123")
try:
    gie.AgsiClient("secret-key-123", session=echo, pause=0).storage(
        "FR", date(2026, 9, 1), date(2026, 9, 2))
    check("another error payload is retried, then raised", False)
except gie.AgsiKeyError:
    check("another error payload is retried, then raised", False, "taken for a bad key")
except gie.AgsiError as exc:
    check("another error payload is retried, then raised", len(echo.calls) == 3, str(len(echo.calls)))
    check("... with the key masked (AGSI quotes it back)",
          "secret-key-123" not in str(exc) and "<key>" in str(exc), str(exc))


class ReadTimeout(Exception):
    """Named like requests' own, which is how the client recognises it."""


class FlakySession(FakeSession):
    def __init__(self, failures, status=None):
        super().__init__(per_page=10)
        self.failures, self.status = failures, status

    def get(self, url, params=None, timeout=None, headers=None):
        if self.status:
            self.calls.append((dict(params), {}))
            response = FakeResponse({})
            response.status_code = self.status

            def refuse():
                raise RuntimeError(f"HTTP {self.status}")
            response.raise_for_status = refuse
            return response
        if self.failures:
            self.failures -= 1
            self.calls.append((dict(params), {}))
            raise ReadTimeout("read timed out")
        return super().get(url, params, timeout, headers)


flaky = FlakySession(failures=2)
got = gie.AgsiClient("k", session=flaky, pause=0).storage("FR", date(2026, 9, 1), date(2026, 9, 3))
check("a read timeout is retried (the 2026-09-30 backfill lost five countries to them)",
      len(got) == 3 and len(flaky.calls) == 3, f"{len(flaky.calls)} calls")
try:
    gie.AgsiClient("k", session=FlakySession(failures=5), pause=0).storage(
        "FR", date(2026, 9, 1), date(2026, 9, 3))
    check("... but not for ever", False)
except ReadTimeout:
    check("... but not for ever", True)
forbidden = FlakySession(failures=0, status=403)
try:
    gie.AgsiClient("k", session=forbidden, pause=0).storage("FR", date(2026, 9, 1), date(2026, 9, 3))
    check("a 403 is not retried", False)
except RuntimeError:
    check("a 403 is not retried", len(forbidden.calls) == 1, str(len(forbidden.calls)))
check("the key is read from the file when no env var",
      gie.load_api_key(gie.save_api_key("  abc123 ", TMP / "key.txt")) in ("abc123", os.environ.get(gie.KEY_ENV)))

print("\n=== sync ===")
store = memory_store()
# The real key (once saved) must never reach a test: the lookup is stubbed.
real_lookup, gie.load_api_key = gie.load_api_key, lambda path=None: None
try:
    result = sync_storage(store, regions=["DE"])
finally:
    gie.load_api_key = real_lookup
check("no key: nothing asked, says how to set one",
      result.no_key and "fund key" in result.summary() and not store.sync_status("gie_storage"))


class RecordingClient:
    def __init__(self, fail=None):
        self.asked, self.fail = [], fail or {}

    def storage(self, region, start, end):
        self.asked.append((region, start, end))
        if region in self.fail:
            raise self.fail[region]
        days = pd.date_range(max(start, date(2026, 9, 1)), end, freq="D")
        return pd.DataFrame({"date": days, "status": "C", "full": 60.0,
                             "gas_in_storage": 600.0, "injection": 100.0, "withdrawal": 20.0,
                             "net_injection": 80.0})


fake = RecordingClient()
today = date(2026, 9, 30)
result = sync_storage(store, client=fake, regions=["EU", "DE"], today=today)
check("first sync reaches back to 2011", [a[1] for a in fake.asked] == [gie.FIRST_DAY] * 2
      and result.ok and set(result.rows) == {"EU", "DE"})
fake.asked.clear()
result = sync_storage(store, client=fake, regions=["EU", "DE"], today=today)
check("asked again within 3 hours: skipped", not fake.asked and result.skipped == ["EU", "DE"])
result = sync_storage(store, client=fake, regions=["EU"], today=today, force=True)
check("later syncs re-ask the last 60 days for revisions",
      fake.asked[-1][1] == date(2026, 9, 30) - timedelta(days=60))
store.upsert("gie_storage", "IT", pd.DataFrame({"date": pd.date_range("2020-01-01", "2026-09-28"),
                                               "full": 50.0}), gie.SOURCE_WORKBOOK)
fake = RecordingClient()
sync_storage(store, client=fake, regions=["IT"], today=today)
check("a region filled from a workbook still gets 2011-2019 on its first API sync",
      fake.asked == [("IT", gie.FIRST_DAY, today)], str(fake.asked))
fake = RecordingClient(fail={"DE": RuntimeError("timeout")})
result = sync_storage(store, client=fake, regions=["EU", "DE", "IT"], today=today, force=True)
check("one region failing does not stop the rest",
      set(result.rows) == {"EU", "IT"} and "DE" in result.failures
      and store.sync_status("gie_storage")["DE"]["error"])
fake = RecordingClient(fail={"EU": gie.AgsiKeyError("Invalid or missing API key")})
result = sync_storage(store, client=fake, regions=["EU", "DE", "IT"], today=today, force=True)
check("a bad key stops at the first region", len(fake.asked) == 1 and "EU" in result.failures)
fake = RecordingClient(fail={"EU": gie.AgsiError("API key: sk-999 busy")})
fake.api_key = "sk-999"
result = sync_storage(store, client=fake, regions=["EU", "DE"], today=today, force=True)
check("any other API error does not stop the sync",
      len(fake.asked) == 2 and set(result.rows) == {"DE"})
check("and the key never reaches the sync log or the summary",
      "sk-999" not in store.sync_status("gie_storage")["EU"]["error"]
      and "sk-999" not in result.summary(), store.sync_status("gie_storage")["EU"]["error"])


# --- the overview on a series whose every value is known --------------------------------
print("\n=== overview ===")
REF = pd.date_range("2001-01-01", "2001-12-31")
DAY_INDEX = {(d.month, d.day): i for i, d in enumerate(REF)}


def full_on(day):
    key = (day.month, day.day) if (day.month, day.day) != (2, 29) else (2, 28)
    return 50.0 + 0.1 * DAY_INDEX[key] + (day.year - 2020)


store = memory_store()
days = pd.date_range("2020-01-01", "2026-09-28", freq="D")
synthetic = pd.DataFrame({"date": days, "status": "C",
                          "full": [full_on(d) for d in days],
                          "gas_in_storage": [10 * full_on(d) for d in days],
                          "working_gas_volume": 1000.0,
                          "injection": 500.0, "withdrawal": 100.0})
synthetic["net_injection"] = synthetic["injection"] - synthetic["withdrawal"]
store.upsert("gie_storage", "EU", synthetic, gie.SOURCE_API)
store.upsert("gie_storage", "DE", synthetic.assign(working_gas_volume=250.0), gie.SOURCE_API)
row = region_snapshot(store, FUNDAMENTALS_BY_KEY["EUSTOR"])
close = lambda a, b: abs(a - b) < 1e-9  # noqa: E731
check("today", close(row["full"], full_on(pd.Timestamp("2026-09-28"))) and row["date"] == date(2026, 9, 28))
check("1-day and 7-day change in pp: +0.1, +0.7",
      close(row["chg_1d"], 0.1) and close(row["chg_7d"], 0.7), f"{row['chg_1d']} {row['chg_7d']}")
check("same day last year, and 1 pp above it", close(row["vs_y1"], 1.0), str(row["vs_y1"]))
check("2021-25 average 3 pp below (offsets 1..5 average 3, this year 6)",
      close(row["vs_avg5"], 3.0) and row["envelope"] == "2021-2025", str(row["vs_avg5"]))
check("above the whole range: position past 100 %", row["position"] > 100, str(row["position"]))
check("stock, capacity and the week's net injection",
      close(row["twh"], 10 * row["full"]) and row["capacity"] == 1000 and close(row["net_7d"], 400))
overview = storage_overview(store)
check("EU first, then by capacity", list(overview["key"]) == ["EUSTOR", "DESTOR"])
uk = synthetic[synthetic["date"] <= "2020-12-30"]
store.upsert("gie_storage", "GB", uk.assign(working_gas_volume=15.0), gie.SOURCE_API)
overview = storage_overview(store)
from finalterminal.fundamentals.service import not_reporting_note
check("a country that stopped reporting (UK after 2020) leaves the table ...",
      list(overview["key"]) == ["EUSTOR", "DESTOR"])
check("... for a footnote", overview.attrs["not_reporting"][0][:2] == ("GBSTOR", "United Kingdom")
      and "GBSTOR (United Kingdom, last Dec 2020)" in not_reporting_note(overview),
      not_reporting_note(overview))

print("\n=== as a price series (the view) ===")
view = FundamentalView.for_command(store, FUNDAMENTALS_BY_KEY["EUSTOR"], ["SEAS", "NET"])
check("the view serves the field asked for",
      view.series_meta.field == "NET" and view.tenor_series("EUSTOR")["last"].iloc[-1] == 400)
check("no tenor beyond spot, no session bars",
      view.tenor_series("EUSTOR", 3).empty and view.ohlc_bars("EUSTOR").empty)
full_meta = FundamentalView.for_command(store, FUNDAMENTALS_BY_KEY["EUSTOR"], []).series_meta
twh_meta = FundamentalView.for_command(store, FUNDAMENTALS_BY_KEY["EUSTOR"], ["TWH"]).series_meta
check("% full compares in pp, a TWh stock also in %, a flow never in %",
      not full_meta.relative_ok and twh_meta.relative_ok and not view.series_meta.relative_ok)
check("drawings kept per series and field", full_meta.drawing_key == "EUSTOR|FULL")


# --- the screens ------------------------------------------------------------------------------
print("\n=== screens ===")
from PySide6 import QtCore, QtWidgets

app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
from finalterminal.desktop.drawings import DrawingStore
from finalterminal.desktop.fund_panel import FundamentalsPanel

settings = QtCore.QSettings(str(TMP / "settings.ini"), QtCore.QSettings.Format.IniFormat)
hist = HistoryPanel(settings=settings, drawing_store=DrawingStore(TMP / "drawings.json"))
eu_full = FundamentalView.for_command(store, FUNDAMENTALS_BY_KEY["EUSTOR"], [])
label = hist.update_view(eu_full, "EUSTOR", ["EUSTOR"], ["5"])
metrics = {m.label: m.value for m in hist.stats_model._metrics} \
    if hasattr(hist.stats_model, "_metrics") else {}
check("HIST names the series and field", label.startswith("HIST  EUSTOR % full  5Y"), label)
check("HIST's chart is keyed for drawings by field", hist.chart.key == "EUSTOR|FULL")
values = [str(v) for v in metrics.values()]
check("HIST: vs average in pp, no volatility",
      any(v == "+3.00 pp" for v in values) and "Annualised vol" not in metrics, str(metrics)[:200])

seas = SeasonalityPanel(settings=settings)
label = seas.update_view(eu_full, "EUSTOR", ["EUSTOR"], ["YOY"])
seas_metrics = {m.label: m.value for m in seas.summary_model._metrics} \
    if hasattr(seas.summary_model, "_metrics") else {}
check("SEAS YOY: the overlay, compared in pp",
      "year overlay" in label and seas_metrics.get("vs 2025") == "+1.00 pp"
      and seas_metrics.get("vs average") == "+3.00 pp", str(seas_metrics)[:200])
net = FundamentalView.for_command(store, FUNDAMENTALS_BY_KEY["EUSTOR"], ["NET"])
label = seas.update_view(net, "EUSTOR", ["EUSTOR"], ["BANDS", "NET"])
check("SEAS BANDS on a flow: no index over a mean near zero",
      "Net injection" in label and seas.mode == "bands", label)

fund = FundamentalsPanel(store)
label = fund.update_view(store, None, [], [])
check("FUND: a row per region with data", fund.model.rowCount() == 2 and "2 regions" in label, label)
fund.update_view(store, "DESTOR", ["DESTOR"], [])
check("FUND DESTOR selects Germany", fund.selected_key() == "DESTOR")
asked = []
fund.command_requested.connect(asked.append)
fund._open_row("storage", fund.model.index(0, 0))
check("Enter on a row opens its SEAS", asked == ["EUSTOR SEAS"], str(asked))
empty = FundamentalsPanel(memory_store())
label = empty.update_view(None, None, [], [])
check("an empty store says how to fill it", "no data yet" in label, label)


# --- the Rhine at Kaub (PEGELONLINE) ---------------------------------------------------
print("\n=== Kaub: readings to days ===")
from finalterminal.fundamentals import pegel

# Every import and sync rewrites the daily copy in historical data/pegel/,
# which git carries. A test must never touch the real one: on 2026-09-30
# an import here did, and a 10-day fake KAUB.csv was committed. Point the
# default somewhere harmless, and check the real file is left alone.
REAL_MIRROR = pegel.MIRROR_DIR / "KAUB.csv"
real_before = REAL_MIRROR.stat().st_mtime_ns if REAL_MIRROR.exists() else None
pegel.MIRROR_DIR = TMP / "pegel_default"
from finalterminal.fundamentals.service import (
    GaugeMismatchError,
    import_file,
    import_levels,
    level_snapshot,
    levels_overview,
    sync_levels,
)

stamps = pd.date_range("2026-09-29 00:00", "2026-09-30 10:00", freq="15min")
api = pd.DataFrame({"timestamp": [t.strftime("%Y-%m-%dT%H:%M:%S+02:00") for t in stamps],
                    "value": [100 - i * 0.5 for i in range(len(stamps))]})
days = pegel.daily_levels(api)
first = days.iloc[0]
check("API offsets read as Berlin wall-clock time: 29 Sep is 96 readings",
      len(days) == 2 and first["readings"] == 96
      and pd.Timestamp(first["updated_at"]) == pd.Timestamp("2026-09-29 23:45"))
check("a day's open / high / low / last / mean",
      (first["level_open"], first["level_max"], first["level_min"], first["level_close"])
      == (100.0, 100.0, 52.5, 52.5) and abs(first["level_mean"] - 76.25) < 1e-9,
      str(first.to_dict()))
check("a complete day has no flag, the day in progress is P",
      first["status"] == "" and days.iloc[1]["status"] == "P")
utc = pd.DataFrame({"timestamp": ["2026-09-29T22:00:00+00:00"], "value": [10]})
check("a UTC stamp lands on the next Berlin day (00:00 CEST)",
      pegel.daily_levels(utc)["date"].iloc[0] == pd.Timestamp("2026-09-30"))

# The 31-day window straddles the DST change twice a year, so it carries
# +02:00 and +01:00 at once. pandas raises on mixed offsets rather than
# coercing, which silently stopped the Kaub sync for six days from the
# changeover on 2026-10-25 until it was caught.
summer = pd.date_range("2026-10-24 00:00", "2026-10-24 23:45", freq="15min")
winter = pd.date_range("2026-10-26 00:00", "2026-10-26 23:45", freq="15min")
dst = pd.DataFrame({
    "timestamp": [t.strftime("%Y-%m-%dT%H:%M:%S+02:00") for t in summer]
                 + [t.strftime("%Y-%m-%dT%H:%M:%S+01:00") for t in winter],
    "value": [50.0] * len(summer) + [60.0] * len(winter)})
mixed_days = pegel.daily_levels(dst)
check("a window spanning the DST change reads both offsets",
      len(mixed_days) == 2
      and list(mixed_days["date"]) == [pd.Timestamp("2026-10-24"),
                                       pd.Timestamp("2026-10-26")]
      and list(mixed_days["readings"]) == [96, 96],
      str(mixed_days[["date", "readings", "level_mean"]].to_dict("records")))
check("wall-clock time survives the changeover (both days start at 00:00)",
      pegel._local(dst["timestamp"]).dt.strftime("%H:%M").iloc[0] == "00:00"
      and pegel._local(dst["timestamp"]).dt.strftime("%H:%M").iloc[len(summer)] == "00:00")

print("\n=== Kaub: files ===")
export = TMP / "pegelonline-kaub-W-20260901-20260930.xlsx"
readings = pd.DataFrame({"timestamp": pd.date_range("2026-09-01", "2026-09-10 23:45", freq="15min")})
readings["value"] = 80.0 - readings.index * 0.05
readings.to_excel(export, sheet_name="pegelonline-kaub-W-2026", index=False)
frame, named, is_daily = pegel.read_file(export)
check("an export: readings, and the gauge from the file name", named == "KAUB" and not is_daily
      and len(frame) == len(readings))
kaub_store = memory_store()
result = import_file(kaub_store, export)
check("fund import routes a gauge file to the gauge",
      result.region == "KAUB" and result.rows == 10, result.summary())
check("... and the mirror copy round-trips as days",
      pegel.write_mirror(kaub_store, "KAUB", TMP / "pegel") == TMP / "pegel" / "KAUB.csv")
again = memory_store()
mirror_result = import_levels(again, TMP / "pegel" / "KAUB.csv", write_mirror=False)
check("rebuilt from the mirror on another computer: same days, same means",
      mirror_result.rows == 10 and np.allclose(
          again.series("wsv_level", "KAUB", "level_mean")["last"],
          kaub_store.series("wsv_level", "KAUB", "level_mean")["last"]))
before = (TMP / "pegel" / "KAUB.csv").stat().st_mtime_ns
pegel.write_mirror(kaub_store, "KAUB", TMP / "pegel")
check("an unchanged mirror is not rewritten", (TMP / "pegel" / "KAUB.csv").stat().st_mtime_ns == before)
anon = TMP / "levels.xlsx"
readings.to_excel(anon, index=False)
try:
    import_levels(memory_store(), anon, write_mirror=False)
    check("a file naming no gauge needs --region", False)
except GaugeMismatchError:
    check("a file naming no gauge needs --region", True)
try:
    import_levels(memory_store(), export, region="MAXAU", write_mirror=False)
    check("a Kaub file loaded as another gauge is refused", False)
except GaugeMismatchError:
    check("a Kaub file loaded as another gauge is refused", True)

print("\n=== Kaub: the live feed ===")
STATION = {"timeseries": [{"shortname": "W", "characteristicValues": [
    {"shortname": "NNW", "value": 25.0, "unit": "cm", "occurrences": ["2018-10-22"]},
    {"shortname": "GlW", "value": 77.0, "unit": "cm", "validFrom": "2023-01-01"},
    {"shortname": "MW", "value": 208.0, "unit": "cm", "timespanStart": "2010-11-01",
     "timespanEnd": "2020-10-31"},
    {"shortname": "TuGLW", "value": 190.0, "unit": "cm"},
    {"shortname": "M_II", "value": 640.0, "unit": "cm"},
    {"shortname": "NW", "value": 25.0, "unit": "cm"}]}]}
marks = pegel.reference_marks(STATION)
check("reference marks read, unknown codes skipped",
      {m["code"] for m in marks} == {"NNW", "GlW", "MW", "TuGLW", "M_II"}
      and next(m for m in marks if m["code"] == "NNW")["note"] == "on 2018-10-22")
refs = {m["code"]: m for m in marks}
check("lines drawn: record low, GlW, mean, HW mark II - not the depth",
      [c for _, _, c in pegel.chart_marks(refs)] == ["NNW", "GlW", "MW", "M_II"])
check("fairway depth: 190 cm at GlW, so 109 cm at -4 cm",
      pegel.fairway_depth(-4.0, refs) == 109.0)


class FakePegel:
    def __init__(self):
        self.asked = []

    def measurements(self, gauge, series="W", start="P31D"):
        self.asked.append((gauge, series))
        stamps = pd.date_range("2026-09-05 23:45", "2026-09-10 12:00", freq="15min")
        value = 50.0 if series == "W" else 400.0
        return pd.DataFrame({"timestamp": [t.strftime("%Y-%m-%dT%H:%M:%S+02:00") for t in stamps],
                             "value": value})

    def station(self, gauge):
        return STATION


feed = FakePegel()
result = sync_levels(kaub_store, client=feed, write_mirror=False)
series = kaub_store.frame("wsv_level", "KAUB").set_index("date")
check("the feed: levels and discharge asked, no key needed",
      result.ok and ("KAUB", "W") in feed.asked and ("KAUB", "Q") in feed.asked)
check("the window's clipped first day does not replace a stored full day",
      series.loc[pd.Timestamp("2026-09-05"), "readings"] == 96)
check("days inside the window are the feed's, the day in progress is P",
      series.loc[pd.Timestamp("2026-09-07"), "level_mean"] == 50.0
      and kaub_store.latest_reading("wsv_level", "KAUB", "level_close")[3] == "P"
      and series.loc[pd.Timestamp("2026-09-07"), "discharge_mean"] == 400.0)
check("the gauge's marks stored", kaub_store.references("wsv_level", "KAUB")["GlW"]["value"] == 77.0)
check("asked again within the hour: skipped",
      sync_levels(kaub_store, client=feed, write_mirror=False).skipped == ["KAUB"])
export_again = import_levels(kaub_store, export, write_mirror=False)
check("an older export cannot undo the feed's days",
      kaub_store.frame("wsv_level", "KAUB").set_index("date")
      .loc[pd.Timestamp("2026-09-07"), "level_mean"] == 50.0)

print("\n=== Kaub: overview and screens ===")
gauge = memory_store()
days = pd.date_range("2020-01-01", "2026-09-30", freq="D")
level = pd.DataFrame({"date": days, "status": "",
                      "level_mean": [full_on(d) for d in days]})
level["level_open"] = level["level_mean"]
level["level_max"] = level["level_mean"] + 5
level["level_min"] = level["level_mean"] - 5
level["level_close"] = level["level_mean"] - 2
level.loc[level.index[-1], "status"] = "P"
level["updated_at"] = pd.to_datetime(level["date"]) + pd.Timedelta(hours=23, minutes=30)
gauge.upsert("wsv_level", "KAUB", level, pegel.SOURCE_EXPORT)
gauge.set_references("wsv_level", "KAUB", marks)
row = level_snapshot(gauge, FUNDAMENTALS_BY_KEY["KAUB"])
last = level.iloc[-1]
check("latest reading, its time, and the day mean",
      row["latest"] == last["level_close"] and row["mean"] == last["level_mean"]
      and row["reading_at"] == pd.Timestamp("2026-09-30 23:30"))
check("vs GlW and depth from the latest reading, cm",
      close(row["vs_glw"], last["level_close"] - 77) and close(row["depth"], 190 + last["level_close"] - 77))
check("1 cm/yr up, so +1 on last year, +3 on the 2021-25 average",
      close(row["vs_y1"], 1.0) and close(row["vs_avg5"], 3.0))
check("above the record low: no flag", row["below_record"] is False)
low = level.copy()
low.loc[low.index[-1], "level_close"] = -4.0
gauge.upsert("wsv_level", "KAUB", low.tail(1), pegel.SOURCE_API)
check("-4 cm is flagged below the record low (25)",
      level_snapshot(gauge, FUNDAMENTALS_BY_KEY["KAUB"])["below_record"] is True)

kaub = FUNDAMENTALS_BY_KEY["KAUB"]
check("KAUB and RHINE are tickers; HIST by default",
      parse("RHINE").function == "HIST" and parse("RHINE").legs == ["KAUB"]
      and parse("KAUB LOW").args == ["LOW"] and parse("KAUB CRV").error)
view = FundamentalView.for_command(gauge, kaub, [])
bars = view.ohlc_bars("KAUB")
check("the level has daily candles: first, high, low, last",
      len(bars) == len(level) and bars.iloc[0]["high"] == level.iloc[0]["level_max"])
check("... the discharge does not",
      FundamentalView.for_command(gauge, kaub, ["FLOW"]).ohlc_bars("KAUB").empty)
check("a level compares in cm, never %; no seasonal index; discharge may use %",
      not view.series_meta.relative_ok and not view.series_meta.ratio
      and FundamentalView.for_command(gauge, kaub, ["Q"]).series_meta.relative_ok)
check("the gauge's marks go to the charts", [c for _, _, c in view.marks()]
      == ["NNW", "GlW", "MW", "M_II"])

label = hist.update_view(view, "KAUB", ["KAUB"], ["CANDLES", "D"])
metrics = {m.label: m.value for m in hist.stats_model._metrics}
check("HIST KAUB CANDLES D: daily candles are allowed",
      hist.chart.mode == "candles" and hist.chart.interval == "D"
      and hist.chart.interval_buttons["D"].isEnabled(), label)
check("HIST: vs GlW, the depth, below the record, the marks",
      metrics.get("vs GlW (equivalent low water)") == "-81.00 cm"
      and metrics.get("Fairway depth, approx.") == "1.09 m"
      and "Below the record low" in metrics and "record low" in metrics, str(metrics)[:300])
check("HIST draws the marks", len(hist.chart.marks) == 4)
hist.update_view(view, "KAUB", ["KAUB"], ["LINE"])
label = seas.update_view(view, "KAUB", ["KAUB"], ["YOY"])
seas_metrics = {m.label: m.value for m in seas.summary_model._metrics}
check("SEAS YOY: compared in cm", seas_metrics.get("vs 2025") == "+1.00 cm"
      and seas_metrics.get("vs average") == "+3.00 cm", str(seas_metrics)[:200])
label = seas.update_view(view, "KAUB", ["KAUB"], ["BANDS"])
check("SEAS BANDS: no seasonal index for a gauge level", "KAUB" in label and seas.mode == "bands")

panel = FundamentalsPanel(gauge)
label = panel.update_view(gauge, "KAUB", ["KAUB"], [])
check("FUND: the Rhine row, flagged", panel.level_model.rowCount() == 1
      and panel.level_model._frame.iloc[0]["flag"] == "BELOW RECORD LOW"
      and panel.selected_key() == "KAUB" and "KAUB -4 cm" in label, label)
panel.update_view(gauge, None, [], [])
panel.update_view(gauge, None, [], ["RHINE"])
check("FUND RHINE (the series as an argument) picks the row too", panel.selected_key() == "KAUB")
asked = []
panel.command_requested.connect(asked.append)
panel._open_row("levels", panel.level_model.index(0, 0))
check("Enter on the Rhine row opens KAUB SEAS", asked == ["KAUB SEAS"])

check("the real historical data/pegel/KAUB.csv was not touched",
      (REAL_MIRROR.stat().st_mtime_ns if REAL_MIRROR.exists() else None) == real_before)

print("\n" + "=" * 60)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
for name in FAIL:
    print("  FAILED:", name)
sys.exit(1 if FAIL else 0)
