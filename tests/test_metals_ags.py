"""Metals and ags from eSignal: the boards, and one instrument per market.

Gold, silver, platinum, palladium, cocoa, corn, soybeans, meal and oil
are eSignal boards beside the Yahoo front-month series of the same
contracts - shown as one instrument (the Yahoo name), CRV / DAY / MON
from the board, HIST / SEAS from either. CBOT wheat, B3 coffee and
aluminium are boards on their own. Pages built here; in-memory store;
no network.

    python tests/test_metals_ags.py
"""
import os
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

import duckdb
import numpy as np
import pandas as pd

from finalterminal.core.command import parse
from finalterminal.core.symbols import (
    INSTRUMENTS,
    INSTRUMENTS_BY_KEY,
    MARKET_TWINS,
    board_family,
    listed_instruments,
    listed_key,
    market_pair,
    resolve,
)
from finalterminal.data import boards
from finalterminal.data.connectors.esignal import ESignalConnector, _clean_num
from finalterminal.data.store import Store

PASS, FAIL = [], []
TMP = Path(tempfile.mkdtemp(prefix="commodex_metals_"))


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}"
          + (f"   {detail}" if detail else ""))


def page(rows) -> str:
    """eSignal's board markup: description (symbol), month, last (nested), change ..."""
    body = []
    for desc, symbol, month, last, change, time_ in rows:
        body.append(
            f"<tr><td>{desc} ( <a href='quote.action?s={symbol}'>{symbol}</a> )</td>"
            f"<td>{month}</td><td><table class='last_settle'><tr><td>{last}</td></tr></table></td>"
            f"<td>{change}</td><td>0.1</td><td>--</td><td>--</td><td>--</td><td>{time_}</td></tr>")
    header = "<tr>" + "".join(f"<th>{h}</th>" for h in
                              ("Contract", "Month", "Last", "Change", "Chg %", "Open",
                               "High", "Low", "Time")) + "</tr>"
    return f"<html><div class='datagrid'><table>{header}{''.join(body)}</table></div></html>"


print("\n=== the page ===")
check("CBOT eighths: 500'2 is 500.25 c/bu, -2'2 is -2.25, 1281'4 is 1281.5",
      (_clean_num("500'2"), _clean_num("-2'2"), _clean_num("1281'4")) == (500.25, -2.25, 1281.5))
check("ordinary prices unchanged", (_clean_num("4,182.40"), _clean_num("-0.40"),
                                     _clean_num("--")) == (4182.4, -0.4, None))
board = ESignalConnector().parse(page([
    ("PLANET LABS PBC", "PL", "--", "17.415", "1.275", "10:21:59"),     # the stock
    ("PLATINUM", "PL V26", "Oct'26", "1,744.5", "39.0", "08:30:07"),
    ("PLATINUM", "PL F27", "Jan'27", "1,734.2", "25.1", "10:06:32")]))
check("a stock on the search page (Planet Labs on PL) is dropped",
      list(board["symbol"]) == ["PL V26", "PL F27"] and board["last"].iloc[0] == 1744.5)
copper = ESignalConnector().parse(page([
    ("COPPER", "OCD 26V-LME", "--", "14,288.0", "--", "16:45:00")]))
check("LME copper keeps its rows: no month, but the symbol has one", len(copper) == 1)
corn = ESignalConnector().parse(page([("CORN", "ZC Z26", "Dec'26", "500'2", "-2'0", "09:28:48")]))
check("a corn row reads 500.25 with a -2.00 change",
      (corn["last"].iloc[0], corn["change"].iloc[0]) == (500.25, -2.0))

print("\n=== the registry ===")
news = ["GC", "SI", "PL", "PA", "ALI", "CC", "ICF", "ZC", "ZW", "ZS", "ZM", "ZL"]
check("twelve eSignal boards added", all(INSTRUMENTS_BY_KEY[k].source == "esignal" for k in news))
aliases = [a.upper() for i in INSTRUMENTS for a in (i.key, *i.aliases)]
check("no alias names two instruments (GC moved from Yahoo gold to the board)",
      len(aliases) == len(set(aliases)))
check("nine are a Yahoo market's board twin", MARKET_TWINS == {
    "GOLD": "GC", "SILVER": "SI", "PLAT": "PL", "PALL": "PA", "COCOA": "CC", "CORN": "ZC",
    "SOY": "ZS", "SOYMEAL": "ZM", "SOYOIL": "ZL"})
listed = {i.key for i in listed_instruments()}
check("listed once: GOLD yes, GC no; CBOT wheat, B3 coffee, aluminium yes",
      "GOLD" in listed and "GC" not in listed and {"ZW", "ICF", "ALI"} <= listed
      and len(listed) == 36)
check("GOLD's boards are GC's; GC shows as GOLD in the picker",
      board_family("GOLD") == {"M": "GC"} and listed_key("GC") == "GOLD"
      and market_pair("GC") == ("GOLD", "GC"))
check("typed: GOLD opens its curve, GC is the board, ALUMINIUM is ALI",
      parse("GOLD").function == "CRV" and parse("GC DAY").legs == ["GC"]
      and resolve("ALUMINIUM").key == "ALI" and resolve("SRW").key == "ZW")
check("native units with USD/t where exact: corn c/bu, meal short ton, B3 coffee per 60 kg bag",
      abs(INSTRUMENTS_BY_KEY["ZC"].per_tonne[0] - 0.393679) < 1e-5
      and INSTRUMENTS_BY_KEY["ICF"].per_tonne == (1000 / 60, "USD")
      and INSTRUMENTS_BY_KEY["GC"].per_tonne is None
      and INSTRUMENTS_BY_KEY["ICF"].price_unit == "USD/60kg bag")

print("\n=== the boards' clocks ===")
# 2026-10-02 23:30 UTC = 19:30 New York (EDT) = 18:30 Chicago (CDT).
polled = datetime(2026, 10, 2, 23, 30)
check("COMEX: 18:45 New York belongs to the next trading day (Globex)",
      boards.trade_day("18:45:00", polled, "GC") == date(2026, 10, 3))
check("CBOT: 18:15 Chicago is still today; after 19:00 it is tomorrow",
      boards.trade_day("18:15:00", polled, "ZC") == date(2026, 10, 2)
      and boards.trade_day("19:05:00", datetime(2026, 10, 3, 0, 30), "ZC") == date(2026, 10, 3))
check("ICE US cocoa and B3 coffee trade within their own day",
      boards.trade_day("13:29:00", polled, "CC") == date(2026, 10, 2)
      and boards.trade_day("16:55:00", polled, "ICF") == date(2026, 10, 2))


print("\n=== one market, two sources ===")
store = Store(duckdb.connect(":memory:"))
# Yahoo GOLD: a long daily front-month history. eSignal GC: two days of
# captured curve points, and today's board.
days = pd.bdate_range("2020-01-02", "2026-10-01")
yahoo = pd.DataFrame({"instrument": "GOLD", "date": days.date, "maturity": "Spot",
                      "maturity_rank": 0, "last": np.linspace(1500, 4150, len(days)),
                      "source": "yahoo"})
store.conn.register("_y", yahoo)
store.conn.execute("INSERT INTO curve_history SELECT * FROM _y")
store.conn.unregister("_y")
for day, shift in ((date(2026, 10, 1), 0.0), (date(2026, 10, 2), 10.0)):
    for rank, (maturity, price) in enumerate((("Spot", 4170.0), ("Month+1", 4185.0),
                                              ("Month+2", 4200.0), ("Month+3", 4214.0))):
        store.conn.execute("INSERT INTO curve_history VALUES (?, ?, ?, ?, ?, ?)",
                           ["GC", day, maturity, rank, price + shift, "esignal_board"])
monthly = pd.DataFrame([{"description": "GOLD", "symbol": f"GC {c}", "month": m, "last": p,
                         "change": ch, "chg_pct": None, "open": None, "high": None,
                         "low": None, "time": "08:05:00"}
                        for c, m, p, ch in (("V26", "Oct'26", 4182.4, 9.5),
                                            ("X26", "Nov'26", 4193.3, 6.2),
                                            ("Z26", "Dec'26", 4208.3, 6.0))])
store.add_quotes("GC", monthly, source="esignal", scraped_at="2026-10-02 12:30:00+00:00")

from finalterminal.analytics.summary import monitor_frame

mon = monitor_frame(store, day=date(2026, 10, 2)).set_index("key")
check("MON: GOLD reads its board - spot 4180 (the board's front), last 4182.4",
      mon.loc["GOLD", "spot"] == 4180.0 and mon.loc["GOLD", "last_price"] == 4182.4
      and mon.loc["GOLD", "polled"].startswith("Oct'26"), str(mon.loc["GOLD", ["spot", "last_price"]].tolist()))
check("... its structure from the board's curve, its seasonal percentile from Yahoo's years",
      mon.loc["GOLD", "structure"] == "contango" and pd.notna(mon.loc["GOLD", "seasonal_pctile"]))
check("a market whose board has not been polled stays on Yahoo (SILVER)",
      mon.loc["SILVER", "structure"] in ("front month only", "") or pd.isna(mon.loc["SILVER", "spot"]))
check("GC itself is not a row of its own", "GC" not in mon.index)

from PySide6 import QtCore, QtWidgets

app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
from finalterminal.desktop.drawings import DrawingStore
from finalterminal.desktop.intraday_panel import IntradayPanel
from finalterminal.desktop.panels import CurvePanel, HistoryPanel, SeasonalityPanel

import finalterminal.desktop.intraday_panel as day_module
real_intraday = day_module.intraday
day_module.intraday = lambda s, key, day=None: real_intraday(s, key, day or date(2026, 10, 2))

settings = QtCore.QSettings(str(TMP / "s.ini"), QtCore.QSettings.Format.IniFormat)
hist = HistoryPanel(settings=settings, drawing_store=DrawingStore(TMP / "d.json"))
spoken = []
hist.status.connect(spoken.append)
label = hist.update_view(store, "GOLD", ["GOLD"], [])
check("HIST GOLD: Yahoo's history by default, with the source toggle shown",
      label.startswith("HIST  GOLD") and hist.source == "yahoo" and not hist.source_bar.isHidden()
      and len(hist.chart.values) == len(days), label)
hist.set_source("esignal")
check("the toggle: the GC board's own record", hist.source == "esignal"
      and spoken[-1].startswith("HIST  GC") and len(hist.chart.values) == 2, spoken[-1])
hist.update_view(store, "GOLD", ["GOLD"], [])
check("the choice sticks", hist.source == "esignal")
hist.update_view(store, "GOLD", ["GOLD"], ["YAHOO"])
check("typed YAHOO wins", hist.source == "yahoo")
hist.update_view(store, "GC", ["GC"], [])
check("GC typed means the board", hist.source == "esignal")
hist.update_view(store, "API4", ["API4"], [])
check("a one-source instrument: no toggle", hist.source is None and hist.source_bar.isHidden())

seas = SeasonalityPanel(settings=settings)
label = seas.update_view(store, "GOLD", ["GOLD"], ["YOY", "YAHOO"])
check("SEAS GOLD YOY: Yahoo's years, toggle shown",
      seas.source == "yahoo" and not seas.source_bar.isHidden() and "GOLD" in label, label)
seas.set_source("esignal")
check("SEAS toggle to the board", seas.source == "esignal")

day = IntradayPanel(settings=settings)
label = day.update_view(store, "GOLD", ["GOLD"], [])
check("DAY GOLD: the GC board's contracts, said so",
      "GOLD (GC)" in label and day.model.rowCount() == 3, label)

crv = CurvePanel()
label = crv.update_view(store, "GOLD", ["GOLD"], [])
check("CRV GOLD: the board's curve", label.startswith("CRV  GOLD (GC)"), label)

print("\n" + "=" * 60)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
for name in FAIL:
    print("  FAILED:", name)
sys.exit(1 if FAIL else 0)
