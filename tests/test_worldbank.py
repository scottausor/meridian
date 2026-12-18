"""Phosphate rock: a monthly World Bank price with no futures market.

The Pink Sheet's layout (title block, series names, units, "1960M01"
months, "…" for no value) is built here; the sync runs against an
in-memory store with a fake download; no network.

    python tests/test_worldbank.py
"""
import io
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

import duckdb
import numpy as np
import openpyxl
import pandas as pd

from finalterminal.analytics.seasonality import observations_per_year, return_horizon
from finalterminal.analytics.summary import history_stats, monitor_frame
from finalterminal.core.command import parse
from finalterminal.core.symbols import INSTRUMENTS_BY_KEY, listed_instruments, resolve
from finalterminal.data import worldbank as wb
from finalterminal.data.connectors.excel_curves import load_future_curve_history
from finalterminal.data.store import Store

PASS, FAIL = [], []
TMP = Path(tempfile.mkdtemp(prefix="commodex_worldbank_"))


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}"
          + (f"   {detail}" if detail else ""))


def pink_sheet(months: dict[str, object]) -> bytes:
    """The Monthly Prices sheet's shape, phosphate rock in its own column."""
    book = openpyxl.Workbook()
    book.active.title = "Mismatch Details"
    sheet = book.create_sheet("Monthly Prices")
    sheet.append(["World Bank Commodity Price Data (The Pink Sheet)"])
    sheet.append(["monthly prices in nominal US dollars, 1960 to present"])
    sheet.append(["(monthly series are available only in nominal US dollar terms)"])
    sheet.append(["Updated on October 02, 2026"])
    sheet.append([None, "Crude oil, Brent", "Coal, South African **", "Phosphate rock"])
    sheet.append([None, "($/bbl)", "($/mt)", "($/mt)"])
    for month, value in months.items():
        sheet.append([month, 70.0, 90.0, value])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def months(first: str, values) -> dict:
    start = pd.Period(first, "M")
    return {f"{(start + k).year}M{(start + k).month:02d}": v for k, v in enumerate(values)}


print("\n=== the instrument ===")
pr = INSTRUMENTS_BY_KEY["PR"]
check("PR is phosphate rock, USD/MT, from the World Bank",
      pr.source == "worldbank" and pr.price_unit == "USD/MT" and pr.url == "Phosphate rock")
check("no curve, and it says it is a monthly price", not pr.has_curve and pr.is_monthly_price)
check("Yahoo and board instruments are not monthly prices",
      not INSTRUMENTS_BY_KEY["GOLD"].is_monthly_price and not INSTRUMENTS_BY_KEY["API4"].is_monthly_price)
check("listed in the picker", "PR" in [i.key for i in listed_instruments()])
check("PHOSPHATE finds it", resolve("PHOSPHATE") is pr and resolve("phosrock") is pr)
command = parse("PR", "API4")
check("typing PR opens HIST, not CRV", command.function == "HIST" and command.legs == ["PR"],
      str(command))

print("\n=== reading the sheet ===")
sheet = pink_sheet({**months("2025-01", [152.5] * 12), **months("2026-01", [152.5] * 5 + [156.9, 170.0, 170.0, 170.0]),
                    "2026M10": "…"})
frame = wb.read_series(sheet, "Phosphate rock")
check("21 months, the '…' month left out", len(frame) == 21, str(len(frame)))
check("filed under the month's first day",
      frame["date"].iloc[0] == pd.Timestamp("2025-01-01")
      and frame["date"].iloc[-1] == pd.Timestamp("2026-09-01"))
check("the column, not its neighbours", frame["last"].iloc[-1] == 170.0
      and frame["last"].iloc[17] == 156.9, str(frame["last"].tolist()[-4:]))
check("names match without the footnote stars",
      wb.read_series(sheet, "Coal, South African")["last"].iloc[0] == 90.0)
check("the sheet's unit is read", wb.unit_of(sheet, "Phosphate rock") == "($/mt)")
try:
    wb.read_series(sheet, "Potassium chloride")
    check("an unknown column raises", False)
except KeyError:
    check("an unknown column raises", True)
curve = wb.as_curve(frame)
check("stored as one Spot point a month",
      (curve["maturity"] == "Spot").all() and (curve["maturity_rank"] == 0).all())

print("\n=== the link ===")


class Page:
    def __init__(self, text, status=200):
        self.text, self.status_code = text, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise wb.requests.HTTPError(str(self.status_code))


link = ("https://thedocs.worldbank.org/en/doc/abc-0050012027/related/"
        "CMO-Historical-Data-Monthly.xlsx")
check("the current edition's address is read from the page",
      wb.workbook_url(lambda *a, **k: Page(f'<a href="{link}">Monthly prices</a>')) == link)
check("the last one seen when the page has none",
      wb.workbook_url(lambda *a, **k: Page("<html></html>")) == wb.FALLBACK_URL)


def unreachable(*args, **kwargs):
    raise wb.requests.ConnectionError("offline")


check("... or cannot be reached", wb.workbook_url(unreachable) == wb.FALLBACK_URL)

print("\n=== syncing ===")
store = Store(duckdb.connect(":memory:"))
downloads = []


def fetch_from(content):
    def fetch():
        downloads.append(1)
        return content
    return fetch


mirror = TMP / "worldbank"
result = wb.sync_worldbank(store, fetch=fetch_from(sheet), today=date(2026, 10, 2), directory=mirror)
check("first sync stores every month", result.synced["PR"]["new"] == 21
      and len(store.tenor_series("PR", 0)) == 21, result.summary())
check("the summary names the latest month", "PR to Sep 2026" in result.summary(), result.summary())
check("its mirror is written, the Yahoo mirrors' layout",
      load_future_curve_history(mirror / "PRFutureCurves.xlsx")["last"].iloc[-1] == 170.0)
check("current on 2 Oct with September stored", wb.is_current(store, "PR", date(2026, 10, 2)))
result = wb.sync_worldbank(store, fetch=fetch_from(sheet), today=date(2026, 10, 20), directory=mirror)
check("... so a later check downloads nothing and says nothing",
      len(downloads) == 1 and result.current == ["PR"] and result.summary() == "")
check("not current once November begins", not wb.is_current(store, "PR", date(2026, 11, 2)))
result = wb.sync_worldbank(store, fetch=fetch_from(sheet), today=date(2026, 11, 3), directory=mirror)
check("before October is published: one download, nothing changes, nothing said",
      len(downloads) == 2 and result.current == ["PR"] and result.summary() == "")

october = pink_sheet({**months("2025-01", [152.5] * 12),
                      **months("2026-01", [152.5] * 5 + [156.9, 170.0, 170.0, 170.0, 175.0])})
result = wb.sync_worldbank(store, fetch=fetch_from(october), today=date(2026, 11, 4), directory=mirror)
check("October arrives", result.synced["PR"]["new"] == 1
      and store.tenor_series("PR", 0)["last"].iloc[-1] == 175.0, result.summary())

revised = pink_sheet({**months("2025-01", [150.0, 150.0] + [152.5] * 10),
                      **months("2026-01", [152.5] * 5 + [156.9, 170.0, 170.0, 170.0, 175.0])})
result = wb.sync_worldbank(store, fetch=fetch_from(revised), today=date(2026, 11, 20),
                           directory=mirror, force=True)
check("a revision of past months is taken (2 of 22 - the World Bank corrects in blocks)",
      result.synced.get("PR", {}).get("changed") == 2
      and store.tenor_series("PR", 0)["last"].iloc[0] == 150.0, result.summary())
older = pink_sheet(months("2025-01", [150.0, 150.0] + [152.5] * 10))
result = wb.sync_worldbank(store, fetch=fetch_from(older), today=date(2026, 11, 20),
                           directory=mirror, force=True)
check("a sheet that would cut the history is refused",
      "PR" in result.refused and len(store.tenor_series("PR", 0)) == 22, str(result.refused))
rewritten = pink_sheet({**months("2025-01", [99.0] * 12),
                        **months("2026-01", [152.5] * 5 + [156.9, 170.0, 170.0, 170.0, 175.0])})
result = wb.sync_worldbank(store, fetch=fetch_from(rewritten), today=date(2026, 11, 20),
                           directory=mirror, force=True)
check("... and so is one rewriting half of it", "PR" in result.refused, str(result.refused))


def offline():
    raise wb.requests.ConnectionError("offline")


result = wb.sync_worldbank(store, fetch=offline, today=date(2026, 12, 3), directory=mirror)
check("offline: a failure, the store untouched",
      result.failures == {"PR": "ConnectionError"} and len(store.tenor_series("PR", 0)) == 22)

print("\n=== monthly analytics ===")
monthly = pd.date_range("2000-01-01", periods=60, freq="MS")
daily = pd.bdate_range("2020-01-01", periods=300)
weekly = pd.date_range("2020-01-03", periods=100, freq="W-FRI")
check("a monthly series is 12 a year, daily 252, weekly 52",
      (observations_per_year(monthly), observations_per_year(daily),
       observations_per_year(weekly)) == (12, 252, 52))
check("SEAS returns over a month: one observation of a monthly series, 21 of a daily",
      return_horizon(monthly) == (1, "1-month") and return_horizon(daily) == (21, "21-day"))
prices = 100.0 * np.exp(np.cumsum(np.tile([0.05, -0.05], 30)))
stats = history_stats(pd.DataFrame({"date": monthly, "last": prices}))
expected = float(np.std(np.diff(np.log(prices)), ddof=1) * np.sqrt(12) * 100)
check("monthly volatility annualises by 12, not 252",
      abs(stats["annualised_vol_pct"] - expected) < 1e-9,
      f"{stats['annualised_vol_pct']:.2f}% vs {expected:.2f}%")
daily_stats = history_stats(pd.DataFrame({"date": daily, "last": 100.0 + np.arange(300) % 3}))
daily_expected = float(np.std(np.diff(np.log(100.0 + np.arange(300) % 3)), ddof=1)
                       * np.sqrt(252) * 100)
check("daily volatility unchanged", abs(daily_stats["annualised_vol_pct"] - daily_expected) < 1e-9)

print("\n=== the screens ===")
mon = monitor_frame(store, day=date(2026, 10, 2)).set_index("key")
row = mon.loc["PR"]
check("MON: the latest month (October), dated 1 Oct",
      row["spot"] == 175.0 and row["date"] == "2026-10-01", f"{row['spot']} {row['date']}")
check("MON: 'monthly average', and no 1D - a month is not a day",
      row["structure"] == "monthly average" and pd.isna(row["change"]))

from PySide6 import QtCore, QtWidgets

app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
from finalterminal.desktop.drawings import DrawingStore
from finalterminal.desktop.intraday_panel import IntradayPanel
from finalterminal.desktop.panels import CurvePanel, DesPanel, HistoryPanel, SeasonalityPanel

settings = QtCore.QSettings(str(TMP / "s.ini"), QtCore.QSettings.Format.IniFormat)
hist = HistoryPanel(settings=settings, drawing_store=DrawingStore(TMP / "d.json"))
label = hist.update_view(store, "PR", ["PR"], [])
check("HIST PR: every month, no source toggle",
      label.startswith("HIST  PR") and len(hist.chart.values) == 22 and hist.source_bar.isHidden(),
      label)

seas = SeasonalityPanel(settings=settings)
label = seas.update_view(store, "PR", ["PR"], ["BANDS"])
headers = [m.label for m in seas.summary_model._metrics if m.is_header]
check("SEAS PR: the bands, with 1-month returns", "PR" in label and "1-month returns" in headers,
      f"{label} {headers}")

crv = CurvePanel()
label = crv.update_view(store, "PR", ["PR"], [])
check("CRV PR says there is no curve, and where to look", "no curve" in label and "HIST" in label,
      label)

day = IntradayPanel(settings=settings)
label = day.update_view(store, "PR", ["PR"], [])
check("DAY PR says there is nothing intraday", "monthly price" in label
      and "nothing to watch" in day.note.text(), label)

des = DesPanel()
des.update_view(store, "PR", ["PR"], [])
source = next(m.value for m in des.physical_model._metrics if m.label == "Data source")
check("DES names the Pink Sheet column", "World Bank Pink Sheet" in source
      and "Phosphate rock" in source, source)

print("\n" + "=" * 60)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
for name in FAIL:
    print("  FAILED:", name)
sys.exit(1 if FAIL else 0)
