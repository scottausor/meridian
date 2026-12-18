"""SEAS year overlay and the HIST analysis tools: numbers first, then widgets.

No network, no real store: synthetic series with hand-checkable values,
in-memory DuckDB, a temp drawings file and temp settings.

    python tests/test_analysis_tools.py
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import duckdb
import numpy as np
import pandas as pd

from finalterminal.analytics import technicals as tx
from finalterminal.analytics.periods import Period, from_setting, parse_period, window
from finalterminal.analytics.seasonality import overlay_monthly, overlay_summary, year_overlay
from finalterminal.core.command import parse
from finalterminal.data.store import Store

PASS, FAIL = [], []
TMP = Path(tempfile.mkdtemp(prefix="commodex_tools_"))


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}"
          + (f"   {detail}" if detail else ""))


print("\n=== candles from one price a day ===")
days = pd.bdate_range("2026-08-31", "2026-09-18")          # three Mon-Fri weeks
prices = np.array([10, 12, 9, 11, 10.5,  11, 11, 11, 11, 11,  8, 9, 14, 13, 12], float)
weekly = tx.to_ohlc(days, prices, "W")
check("one candle per week", len(weekly) == 3, str(len(weekly)))
check("first / highest / lowest / last of the week",
      weekly.iloc[0][["open", "high", "low", "close"]].tolist() == [10, 12, 9, 10.5]
      and weekly.iloc[2][["open", "high", "low", "close"]].tolist() == [8, 14, 8, 12])
check("each candle knows the dates it spans",
      (weekly.iloc[0]["start"], weekly.iloc[0]["end"])
      == (pd.Timestamp("2026-08-31"), pd.Timestamp("2026-09-04")))
monthly = tx.to_ohlc(days, prices, "M")
check("monthly: August's one day, then September",
      len(monthly) == 2 and monthly.iloc[0]["open"] == 10 and monthly.iloc[1]["close"] == 12)

bars = pd.DataFrame({"date": days[:5], "open": [10, 11, None, 11, 10],
                     "high": [12, 12.5, 11, 11.5, 11], "low": [9.5, 10.5, 9, 10.5, 9.8],
                     "close": [11, 10.8, 10, 11.2, 10.4]})
daily = tx.resample_bars(bars, "D")
check("daily candles are the session bars",
      len(daily) == 5 and daily.iloc[0][["open", "high", "low", "close"]].tolist() == [10, 12, 9.5, 11])
check("a bar missing its open is drawn from its close", daily.iloc[2]["open"] == 10)
week = tx.resample_bars(bars, "W")
check("session bars to a weekly candle: first open, max high, min low, last close",
      week.iloc[0][["open", "high", "low", "close"]].tolist() == [10, 12.5, 9, 10.4])

print("\n=== studies ===")
series = pd.Series([1.0, 2, 3, 4, 5, 6])
check("SMA", tx.sma(series, 3).tolist()[2:] == [2.0, 3.0, 4.0, 5.0]
      and tx.sma(series, 3).isna().sum() == 2)
bands = tx.bollinger(pd.Series([2.0, 4, 4, 4, 5, 5, 7, 9]), window=8, k=2)
check("Bollinger: population standard deviation (2.0 here), 2 sigma",
      bands.iloc[-1].round(6).tolist() == [5.0, 9.0, 1.0], str(bands.iloc[-1].tolist()))
check("RSI of a steady rise is 100", tx.rsi(pd.Series(np.arange(30.0))).iloc[-1] == 100.0)
check("RSI of a steady fall is 0", tx.rsi(pd.Series(np.arange(30.0, 0, -1))).iloc[-1] == 0.0)
flat = tx.rsi(pd.Series([5.0] * 30)).iloc[-1]
check("RSI of a flat line is 50", flat == 50.0, str(flat))
swing = tx.rsi(pd.Series([10.0, 11] * 20), 14).iloc[-1]
check("RSI of an even up-down swing sits near 50", 45 < swing < 55, f"{swing:.1f}")
levels = dict(tx.fib_levels(100.0, 150.0))
check("Fibonacci: 0% at the end of the move, 100% at its start, 61.8% between",
      levels[0.0] == 150.0 and levels[1.0] == 100.0 and abs(levels[0.618] - 119.1) < 1e-9)
m = tx.measure(0.0, 100.0, 10 * 86400.0, 112.0)
check("measure: change, % and days", (m["change"], m["change_pct"], m["days"]) == (12.0, 12.0, 10.0))

print("\n=== year overlay ===")
# Every business day 2019..30 Sep 2026, valued year*10 + day-of-year/1000,
# so each value says which year and day it came from.
dates = pd.bdate_range("2019-01-02", "2026-09-30")
dates = dates[~((dates.month == 1) & (dates.day == 1))]      # New Year: no print
values = dates.year * 10 + dates.dayofyear / 1000.0
frame = pd.DataFrame({"date": dates, "last": values})
overlay = year_overlay(frame, envelope_years=5, compare=2)
check("365 calendar days", len(overlay) == 365)
check("the years it used",
      overlay.attrs == {"current_year": 2026, "compare_years": [2025, 2024],
                        "envelope_years": [2021, 2022, 2023, 2024, 2025]}, str(overlay.attrs))
day = overlay.set_index("label")
check("this year stops at its latest print (30 Sep)",
      pd.notna(day.loc["30 Sep", "current"]) and pd.isna(day.loc["01 Oct", "current"]))
check("past years run to 31 Dec, weekends carrying the last price",
      pd.notna(day.loc["31 Dec", "y1"]) and day.loc["31 Dec", "y1"] == day.loc["31 Dec", "y1"])
check("a weekend day carries Friday's price (Sat 3 Oct 2026 is not here; Sat 4 Oct 2025 is)",
      day.loc["04 Oct", "y1"] == 2025 * 10 + pd.Timestamp("2025-10-03").dayofyear / 1000.0)
check("1 Jan (no print) carries the previous year's last price",
      day.loc["01 Jan", "current"] == 2025 * 10 + pd.Timestamp("2025-12-31").dayofyear / 1000.0)
check("the envelope is the lowest and highest of 2021-2025 each day",
      day.loc["15 Jun", "env_min"] == day.loc["15 Jun", "env_min"]
      and int(day.loc["15 Jun", "env_min"] // 10) == 2021
      and int(day.loc["15 Jun", "env_max"] // 10) == 2025 and day.loc["15 Jun", "env_n"] == 5)
check("and its average", abs(day.loc["15 Jun", "env_avg"] // 10 - 2023) < 1e-9)
leap = year_overlay(pd.DataFrame({"date": pd.to_datetime(["2024-02-28", "2024-02-29", "2024-03-01"]),
                                  "last": [1.0, 2.0, 3.0]}))
check("29 February is dropped, not shifted into March",
      leap.set_index("label").loc["01 Mar", "current"] == 3.0
      and leap.set_index("label").loc["28 Feb", "current"] == 1.0)
summary = overlay_summary(overlay)
check("today against last year and the range",
      summary["label"] == "30 Sep" and round(summary["vs_y1_pct"], 3) == round(
          100 * (summary["current"] / summary["y1"] - 1), 3)
      and summary["range_position"] > 100, str({k: summary[k] for k in ("label", "range_position")}))
table = overlay_monthly(overlay)
check("monthly table: 12 months, this year blank after September",
      len(table) == 12 and pd.isna(table.loc["Oct", "current"]) and pd.notna(table.loc["Sep", "current"]))
check("a series too short for an envelope still overlays",
      year_overlay(frame[frame["date"] >= "2026-01-01"])["env_n"].max() == 0)

print("\n=== session bars in the store ===")
store = Store(duckdb.connect(":memory:"))
n = store.replace_ohlc_bars("GOLD", bars, source="yahoo")
check("stored, leaving out the newest (possibly live) bar", n == 4 and len(store.ohlc_bars("GOLD")) == 4)
store.replace_ohlc_bars("GOLD", bars.iloc[:3], source="yahoo")
check("a new download replaces the old one", len(store.ohlc_bars("GOLD")) == 2)

print("\n=== command words ===")
check("HIST takes chart words as arguments",
      parse("API4 HIST 5 CANDLES W").args == ["5", "CANDLES", "W"])
check("SEAS YOY", parse("API4 SEAS YOY").function == "SEAS")

print("\n=== the HIST chart ===")
from PySide6 import QtCore, QtWidgets  # noqa: E402

app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
from finalterminal.desktop.analysis_chart import AnalysisChart  # noqa: E402
from finalterminal.desktop.charts import to_epoch  # noqa: E402
from finalterminal.desktop.drawings import DrawingStore  # noqa: E402
from finalterminal.desktop.panels import HistoryPanel, SeasonalityPanel  # noqa: E402

settings = QtCore.QSettings(str(TMP / "settings.ini"), QtCore.QSettings.Format.IniFormat)
drawings_path = TMP / "drawings.json"
chart = AnalysisChart(settings=settings, drawing_store=DrawingStore(drawings_path))
history = pd.DataFrame({"date": pd.bdate_range("2025-01-01", "2026-09-30")})
history["last"] = 100 + np.sin(np.arange(len(history)) / 20.0) * 10
chart.render("TEST|Spot", history["date"], history["last"], title="TEST")
check("line by default", chart.mode == "line" and chart._x.size == len(history))
chart.set_mode("candles")
check("candles: weekly by default, daily greyed without session bars",
      chart.interval == "W" and not chart.interval_buttons["D"].isEnabled()
      and len(chart._candles) > 80)
check("the candle readout gives O/H/L/C",
      " O " in chart.format_readout(float(chart._x[5]), 0.0))
chart.render("TEST|Spot", history["date"], history["last"],
             bars=history.assign(open=history["last"], high=history["last"] + 1,
                                 low=history["last"] - 1, close=history["last"]))
chart.set_interval("D")
check("with session bars, daily candles", chart.interval_buttons["D"].isEnabled()
      and len(chart._candles) == len(history))
for name in ("ma20", "ma200", "bb", "rsi"):
    chart.toggle_overlay(name, True)
check("studies switch on, RSI in its own pane",
      {"ma20", "ma200", "bb", "rsi"} <= chart.overlays and not chart.rsi_plot.isHidden())
fresh = AnalysisChart(settings=settings)
check("chart settings stick between sessions",
      fresh.mode == "candles" and settings.value("hist/interval") == "D"
      and "rsi" in fresh.overlays)
check("but daily candles fall back to weekly where there are no session bars",
      fresh.interval == "W")


def xy(date, price):
    return (float(to_epoch([pd.Timestamp(date)])[0]), price)


chart.set_tool("trend")
chart.click(xy("2025-03-03", 95.0))
check("first click: a half-drawn line, waiting", len(chart.pending) == 1 and chart.tool == "trend")
chart.click(xy("2025-09-01", 108.0))
check("second click: a trend line, and back to the cursor",
      [s["kind"] for s in chart.specs] == ["trend"] and chart.tool is None)
check("saved to the drawings file",
      [d["kind"] for d in DrawingStore(drawings_path).get("TEST|Spot")] == ["trend"])
chart.set_tool("hline")
chart.click(xy("2025-06-02", 104.5))
chart.set_tool("fib")
chart.click(xy("2025-02-03", 90.0))
chart.click(xy("2026-06-01", 110.0))
fib = next(d for d in chart.drawings if d.kind == "fib")
check("Fibonacci: seven levels, labelled",
      len(fib.levels) == 7 and fib.labels[4].textItem.toPlainText().startswith("61.8%"))
chart.set_tool("ray")
chart.click(xy("2025-01-06", 100.0))
chart.click(xy("2025-02-03", 101.0))
ray = next(d for d in chart.drawings if d.kind == "ray")
xs, ys = ray.extension.getData()
check("a ray carries on past its second point, on the same slope",
      xs[-1] > chart._x_range[1] and abs((ys[-1] - 100.0) / (xs[-1] - xs[0] + (xs[0] - xy("2025-01-06", 0)[0]))
                                         - 1.0 / (xy("2025-02-03", 0)[0] - xy("2025-01-06", 0)[0])) < 1e-12)
chart.set_tool("measure")
chart.click(xy("2025-01-06", 100.0))
chart.click(xy("2025-01-16", 110.0))
check("measure shows its box but is never saved",
      len(chart.measure.items) == 2 and all(s["kind"] != "measure" for s in chart.specs))
check("Esc clears it", chart.cancel_pending() and not chart.measure.items)
chart.set_tool("vline")
check("Esc also drops an active tool", chart.cancel_pending() and chart.tool is None)
check("nothing pending: Esc is left for going back", chart.cancel_pending() is False)

reopened = AnalysisChart(drawing_store=DrawingStore(drawings_path))
reopened.render("TEST|Spot", history["date"], history["last"])
check("drawings come back with the chart",
      sorted(s["kind"] for s in reopened.specs) == ["fib", "hline", "ray", "trend"])
reopened._remove_drawing(next(d for d in reopened.drawings if d.kind == "hline"))
check("right-click removal is saved",
      sorted(d["kind"] for d in DrawingStore(drawings_path).get("TEST|Spot")) == ["fib", "ray", "trend"])
other = AnalysisChart(drawing_store=DrawingStore(drawings_path))
other.render("OTHER|Spot", history["date"], history["last"])
check("drawings belong to their instrument and tenor", other.specs == [])
reopened.clear_drawings(confirm=False)
check("clear removes them all", DrawingStore(drawings_path).get("TEST|Spot") == [])

print("\n=== the screens ===")
mem = Store(duckdb.connect(":memory:"))
mem.add_curve_history("GOLD", frame.assign(maturity="Spot", maturity_rank=0), source="yahoo")
mem.replace_ohlc_bars("GOLD", pd.DataFrame({"date": dates, "open": values, "high": values + 1,
                                            "low": values - 1, "close": values}), source="yahoo")
hist = HistoryPanel(settings=QtCore.QSettings(str(TMP / "h.ini"), QtCore.QSettings.Format.IniFormat),
                    drawing_store=DrawingStore(TMP / "h.json"))
label = hist.update_view(mem, "GOLD", ["GOLD"], ["2", "CANDLES", "D"])
check("HIST GOLD 2 CANDLES D: daily candles from the session bars",
      label == "HIST  GOLD  Spot  2Y  candles D" and len(hist.chart._candles) > 500, label)
check("the whole history loads, the view opens on the two years",
      hist.chart.values.size == len(frame) and hist.chart.view_from is not None)
check("Esc on HIST cancels a tool first", (hist.chart.set_tool("fib"), hist.cancel_pending())[1])

print("\n=== HIST's window: 1M 3M 6M YTD 1Y 2Y 5Y ALL, or dates ===")
check("the buttons, typed: 3M, YTD, ALL", [parse_period([t]).code for t in ("3m", "YTD", "all")]
      == ["3M", "YTD", "ALL"])
check("any number of months or years, and a bare number is years as before",
      parse_period(["18M"]).code == "18M" and parse_period(["10y"]).code == "10Y"
      and parse_period(["5"]).code == "5Y")
check("tenors and candle intervals are not periods",
      parse_period(["M12"]) is None and parse_period(["M"]) is None and parse_period(["CANDLES"]) is None)
typed = parse_period(["2022-12-31", "2020-01-01"])
check("two dates are a range, in either order",
      typed.code == "RANGE" and typed.start == pd.Timestamp("2020-01-01")
      and typed.end == pd.Timestamp("2022-12-31"), typed.label)
check("one date runs to the end", parse_period(["2024-06-01"]).end is None)
last, first = pd.Timestamp("2026-10-16"), pd.Timestamp("2000-01-03")
check("1M, 3M, 1Y count back from the series' last date",
      Period("1M").bounds(first, last)[0] == pd.Timestamp("2026-09-16")
      and Period("3M").bounds(first, last)[0] == pd.Timestamp("2026-07-16")
      and Period("1Y").bounds(first, last)[0] == pd.Timestamp("2025-10-16"))
check("YTD from 1 January of that year", Period("YTD").bounds(first, last)[0]
      == pd.Timestamp("2026-01-01"))
check("a window longer than the history starts at its first day",
      Period("5Y").bounds(pd.Timestamp("2024-03-01"), last)[0] == pd.Timestamp("2024-03-01"))
check("saved and read back, a range included",
      from_setting(typed.to_setting()) == typed and from_setting("YTD") == Period("YTD")
      and from_setting("nonsense") is None)
inside, start, end = window(frame, Period("6M"))
check("the window's rows, and its bounds for the chart",
      inside["date"].min() >= start and inside["date"].max() == end == frame["date"].max())

periods = HistoryPanel(settings=QtCore.QSettings(str(TMP / "p.ini"), QtCore.QSettings.Format.IniFormat),
                       drawing_store=DrawingStore(TMP / "p.json"))
spoken = []
periods.status.connect(spoken.append)
label = periods.update_view(mem, "GOLD", ["GOLD"], [])
check("HIST opens on the whole history by default, ALL lit",
      label.startswith("HIST  GOLD  Spot  ALL") and periods.period_bar.buttons["ALL"].isChecked()
      and periods.chart.view_from is None, label)
check("eight period buttons, in order", list(periods.period_bar.buttons)
      == ["1M", "3M", "6M", "YTD", "1Y", "2Y", "5Y", "ALL"])
periods.period_bar.buttons["3M"].click()
last_day = pd.Timestamp(frame["date"].max())
check("3M: the view opens on the last three months, stats over them",
      spoken and "3M" in spoken[-1] and periods.chart.view_from == last_day - pd.DateOffset(months=3)
      and periods.chart.view_to == last_day, spoken[-1] if spoken else "")
check("... and FROM / TO show that window",
      pd.Timestamp(periods.date_from.date().toPython()) == last_day - pd.DateOffset(months=3)
      and pd.Timestamp(periods.date_to.date().toPython()) == last_day)
window_obs = next(m.value for m in periods.stats_model._metrics if m.label == "Observations")
check("the statistics are the window's, not the whole history's",
      int(window_obs.replace(",", "")) < len(frame), window_obs)
label = periods.update_view(mem, "GOLD", ["GOLD"], [])
check("the period sticks to the next HIST", "3M" in label, label)
periods.date_from.setDate(QtCore.QDate(2025, 1, 2))
periods.date_to.setDate(QtCore.QDate(2025, 6, 30))
check("dates chosen: a range, no button lit",
      "2025-01-02 to 2025-06-30" in spoken[-1] and periods.chart.view_to == pd.Timestamp("2025-06-30")
      and not any(b.isChecked() for b in periods.period_bar.buttons.values()), spoken[-1])
label = periods.update_view(mem, "GOLD", ["GOLD"], ["YTD", "CANDLES", "W"])
check("typed YTD with weekly candles", "YTD" in label and "candles W" in label
      and periods.period_bar.buttons["YTD"].isChecked(), label)
label = periods.update_view(mem, "GOLD", ["GOLD"], ["ALL", "LINE"])
check("ALL again: the whole history in view", "ALL" in label and periods.chart.view_from is None)

seas = SeasonalityPanel(settings=QtCore.QSettings(str(TMP / "s.ini"), QtCore.QSettings.Format.IniFormat))
label = seas.update_view(mem, "GOLD", ["GOLD"], [])
check("SEAS opens on the percentile bands, as before",
      seas.chart_stack.currentIndex() == 0 and "10y" in label, label)
spoken = []
seas.status.connect(spoken.append)
seas.set_mode("overlay")
check("the toggle switches to the year overlay, on the same instrument",
      seas.chart_stack.currentIndex() == 1 and spoken and "year overlay" in spoken[-1], str(spoken))
check("its table: months by year, then the range",
      [c.header for c in seas.overlay_model.columns][:4] == ["Month", "2026", "2025", "2024"])
check("and the choice sticks", SeasonalityPanel(settings=seas.settings).mode == "overlay")
label = seas.update_view(mem, "GOLD", ["GOLD"], ["BANDS"])
check("SEAS BANDS switches back from the command line",
      seas.chart_stack.currentIndex() == 0 and seas.mode == "bands")
label = seas.update_view(mem, "GOLD", ["GOLD"], ["YOY", "3"])
check("SEAS YOY 3: a three-year range", "(2023-2025 range)" in label, label)

print("\n" + "=" * 60)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
for name in FAIL:
    print("  FAILED:", name)
sys.exit(1 if FAIL else 0)
