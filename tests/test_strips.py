"""The contract summary and the one-instrument-per-index toggles.

Boards are written straight into an in-memory store, as one poll at
09:30 Zurich on Thu 1 Oct 2026: traded rows carry today's trade time and
a change, untraded ones the 13:00:00 stamp and none - the same shapes the
real eSignal boards give (see test_boards.py). No network.

    python tests/test_strips.py
"""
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
import pandas as pd

from finalterminal.core.symbols import INSTRUMENTS, board_family, display_name, listed_instruments
from finalterminal.data.store import Store
from finalterminal.data.strips import strip_family, strip_summary

PASS, FAIL = [], []
TMP = Path(tempfile.mkdtemp(prefix="commodex_strips_"))
DAY = date(2026, 10, 1)
POLLED = "2026-10-01 07:30:00+00:00"          # 09:30 in Zurich


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}"
          + (f"   {detail}" if detail else ""))


def board(rows):
    """(month, last, change) - change None means untraded today."""
    return pd.DataFrame([{
        "description": "TEST", "symbol": f"T {m}", "month": m, "last": last,
        "change": change, "chg_pct": None, "open": None, "high": None, "low": None,
        "time": "13:00:00" if change is None else "07:05:00"} for m, last, change in rows])


def months(start: str, count: int, first: float, step: float = -0.5, traded=()):
    out = []
    for i, m in enumerate(pd.date_range(start, periods=count, freq="MS")):
        label = f"{m:%b'%y}"
        out.append((label, round(first + i * step, 2), 1.0 if label in traded else None))
    return out


store = Store(duckdb.connect(":memory:"))
# API4: a dead row first (as on the real board), then Oct-26 to Dec-28.
store.add_quotes("API4", board([("Mar'26", None, None)]
                               + months("2026-10-01", 27, 128.0, traded=("Nov'26",))),
                 source="esignal", scraped_at=POLLED)
store.add_quotes("API4Q", board([("Oct'26", 127.3, None), ("Jan'27", 125.9, 1.38),
                                 ("Apr'27", 122.18, None), ("Jul'27", 120.98, None),
                                 ("Oct'27", 121.2, None)]), source="esignal", scraped_at=POLLED)
store.add_quotes("API4Y", board([("Jan'27", 122.25, 0.5), ("Jan'28", 116.38, None)]),
                 source="esignal", scraped_at=POLLED)
# TTF: October has expired, so the board starts in November; every month to Dec-28.
store.add_quotes("TTF", board(months("2026-11-01", 26, 73.0, step=-1.0, traded=("Nov'26",))),
                 source="esignal", scraped_at=POLLED)
# JKM: like TTF, but missing Jul-27 - so Q3-27 and Cal-27 cannot be averaged.
jkm = [row for row in months("2026-11-01", 26, 25.0, step=-0.1) if row[0] != "Jul'27"]
store.add_quotes("JKM", board(jkm), source="esignal", scraped_at=POLLED)


print("\n=== one instrument per index ===")
listed = listed_instruments()
check("the picker and MON list each index once: 36 of 53 instruments",
      len(listed) == 36 and len(INSTRUMENTS) == 53
      and not [i for i in listed if i.key.endswith(("Q", "Y")) and i.granularity != "monthly"])
check("API4Q and API4Y are still instruments - typed tickers work",
      {"API4Q", "API4Y"} <= {i.key for i in INSTRUMENTS})
check("an index's boards from any of them",
      board_family("API4Q") == {"M": "API4", "Q": "API4Q", "Y": "API4Y"}
      and board_family("TTF") == {"M": "TTF"} and board_family("NOPE") == {})
api4 = next(i for i in INSTRUMENTS if i.key == "API4")
check("listed without '(monthly)'", display_name(api4) == "API4 - Richards Bay Coal")

print("\n=== which instruments get a summary ===")
check("the coal indices, from any of their boards",
      all(strip_family(k).quarterly == "API4Q" for k in ("API4", "API4Q", "API4Y"))
      and strip_family("GCRB").yearly == "GCRBY")
check("TTF, JKM, HH, Brent, WTI, iron ore: monthly only, derived",
      all(strip_family(k) is not None and strip_family(k).quarterly is None
          for k in ("TTF", "JKM", "HH", "BRN", "WTI", "TIO")))
check("not LME copper (daily prompts) nor a Yahoo front month",
      strip_family("CU") is None and strip_family("GOLD") is None and strip_family("BRN.Y") is None)


print("\n=== the summary: a coal index with its own boards ===")
summary = strip_summary(store, "API4Y", DAY)
table = summary.table.set_index("tenor")
check("nine tenors, in order", list(summary.table["tenor"]) == [
    "Prompt Month", "Month +1", "Month +2", "Month +3", "Quarter +1", "Quarter +2",
    "Quarter +3", "Prompt Cal", "Cal +1"])
check("prompt month is the board's front, past the dead Mar'26 row: Oct'26",
      table.loc["Prompt Month", "contract"] == "Oct'26" and table.loc["Prompt Month", "last"] == 128.0)
check("months +1..+3: Nov, Dec, Jan",
      list(table.loc[["Month +1", "Month +2", "Month +3"], "contract"]) == ["Nov'26", "Dec'26", "Jan'27"])
check("Nov traded: last 127.5, open last - change = 126.5, move +1",
      table.loc["Month +1", "move"] == 1.0 and table.loc["Month +1", "open"] == 126.5)
check("untraded: the open is the last, the move zero",
      table.loc["Month +2", "move"] == 0.0)
check("quarters from the quarterly board, after the current one: Q1-27, Q2-27, Q3-27",
      list(table.loc[["Quarter +1", "Quarter +2", "Quarter +3"], "contract"])
      == ["Q1-27", "Q2-27", "Q3-27"]
      and table.loc["Quarter +1", "last"] == 125.9
      and abs(table.loc["Quarter +1", "move"] - 1.38) < 1e-9
      and table.loc["Quarter +1", "source"] == "quarterly board")
check("the board's Q1-27 (125.90), not the average of Jan-Mar (126.00)",
      table.loc["Quarter +1", "last"] == 125.9 and (126.5 + 126.0 + 125.5) / 3 == 126.0)
check("cals from the yearly board: Cal-27 122.25 (+0.5), Cal-28 116.38",
      table.loc["Prompt Cal", "contract"] == "Cal-27" and table.loc["Prompt Cal", "last"] == 122.25
      and table.loc["Prompt Cal", "move"] == 0.5 and table.loc["Cal +1", "last"] == 116.38
      and table.loc["Cal +1", "source"] == "yearly board")


print("\n=== the summary: derived from the months ===")
ttf = strip_summary(store, "TTF", DAY).table.set_index("tenor")
check("TTF's prompt is November - October expired", ttf.loc["Prompt Month", "contract"] == "Nov'26")
check("Q1-27 = mean of Jan, Feb, Mar (71, 70, 69) = 70",
      ttf.loc["Quarter +1", "last"] == 70.0 and ttf.loc["Quarter +1", "source"] == "avg of 3 months")
check("Cal-27 = mean of its 12 months (71 .. 60) = 65.5",
      ttf.loc["Prompt Cal", "last"] == 65.5 and ttf.loc["Prompt Cal", "source"] == "avg of 12 months")
check("an untraded strip moves zero; the open is averaged too",
      ttf.loc["Quarter +1", "move"] == 0.0 and ttf.loc["Quarter +1", "open"] == 70.0)
jk = strip_summary(store, "JKM", DAY).table.set_index("tenor")
check("one month missing: no Q3-27 and no Cal-27 rather than a wrong average",
      pd.isna(jk.loc["Quarter +3", "last"]) and jk.loc["Quarter +3", "source"] == "needs all 3 months"
      and pd.isna(jk.loc["Prompt Cal", "last"]) and pd.notna(jk.loc["Cal +1", "last"]))
empty = Store(duckdb.connect(":memory:"))
check("never polled: an empty summary, not an error", strip_summary(empty, "API4").empty)


print("\n=== DAY: one instrument, four views ===")
from PySide6 import QtCore, QtWidgets

app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
from finalterminal.desktop.intraday_panel import IntradayPanel
from finalterminal.desktop.panels import CurvePanel

import finalterminal.desktop.intraday_panel as day_module
import finalterminal.data.strips as strips_module
# DAY reads "today"; pin it to the test day.
real_intraday = day_module.intraday
day_module.intraday = lambda s, key, day=None: real_intraday(s, key, day or DAY)
real_latest = strips_module._latest_day

settings = QtCore.QSettings(str(TMP / "day.ini"), QtCore.QSettings.Format.IniFormat)
day = IntradayPanel(settings=settings)
spoken = []
day.status.connect(spoken.append)
label = day.update_view(store, "API4", ["API4"], ["SUMMARY"])
shown = {c for c, b in day.toggle.buttons.items() if not b.isHidden()}
check("API4: SUMMARY / MONTHLY / QUARTERLY / YEARLY", shown == {"S", "M", "Q", "Y"})
check("SUMMARY: the nine tenors", day.view_code == "S" and day.model.rowCount() == 9
      and "API4 summary" in label, label)
day.set_view("Q")
check("the toggle: the quarterly board, labelled Q4-26, Q1-27 ...",
      day.view_code == "Q" and day.model.raw_value(0, 0) == "Q4-26"
      and day.model.raw_value(1, 0) == "Q1-27" and "API4 quarterly" in spoken[-1], spoken[-1])
day.set_view("Y")
check("... and the yearly one: Cal-27, Cal-28",
      [day.model.raw_value(r, 0) for r in range(day.model.rowCount())] == ["Cal-27", "Cal-28"])
day.update_view(store, "API4", ["API4"], [])
check("the choice sticks", day.view_code == "Y")
day.update_view(store, "API4", ["API4"], ["M"])
check("DAY M: back to the monthly board", day.view_code == "M"
      and day.model.raw_value(0, 0) == "Oct'26")
day.update_view(store, "API4Q", ["API4Q"], [])
check("API4Q DAY opens on the quarterly board", day.view_code == "Q")
day.update_view(store, "API4", ["API4"], ["CAL"])
check("API4 DAY CAL: the yearly board", day.view_code == "Y")
day.update_view(store, "TTF", ["TTF"], [])
shown = {c for c, b in day.toggle.buttons.items() if not b.isHidden()}
check("TTF: SUMMARY / MONTHLY, and a remembered YEARLY falls back to monthly",
      shown == {"S", "M"} and day.view_code == "M")
day.update_view(store, "GOLD", ["GOLD"], [])
check("gold: no toggle", day.toggle.isHidden() and day.view_code == "M")


print("\n=== CRV: the board toggle ===")
crv = CurvePanel()
crv.board = "Q"
ladder = pd.DataFrame({"maturity": ["Month+1", "Month+2"], "maturity_rank": [1, 2],
                       "last": [126.0, 122.18]})
check("a quarterly curve's tenors named by contract: Q1-27, Q2-27",
      list(crv._board_labels(ladder, "2026-10-01")["maturity"]) == ["Q1-27", "Q2-27"])
crv.board = "Y"
ladder0 = pd.DataFrame({"maturity": ["Spot", "Month+1"], "maturity_rank": [0, 1], "last": [1, 2]})
check("a yearly curve's: Cal-27, Cal-28",
      list(crv._board_labels(ladder0, "2026-10-01")["maturity"]) == ["Cal-27", "Cal-28"])
crv.board = "M"
check("the monthly curve keeps its own labels",
      list(crv._board_labels(ladder, "2026-10-01")["maturity"]) == ["Month+1", "Month+2"])

print("\n" + "=" * 60)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
for name in FAIL:
    print("  FAILED:", name)
sys.exit(1 if FAIL else 0)
