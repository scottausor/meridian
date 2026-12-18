"""The function strip, driven through the real MainWindow, headless.

Builds the actual window - both sections, both stores - against a copy
of the commodity database (so the real one is never opened) and a fake
equity feed, then presses every key on the strip and checks the screen,
the lit button and the instrument picker agree afterwards.

    QT_QPA_PLATFORM=offscreen python tests/test_navbar.py
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# The offscreen platform ships no fonts of its own; point it at the
# system's so the screenshot shows glyphs rather than boxes.
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import duckdb
from PySide6 import QtCore, QtWidgets

from finalterminal.core.command import Command
from finalterminal.equities import provider, service
from finalterminal.equities.store import EquityStore
from finalterminal.fundamentals.store import FundamentalsStore
from finalterminal.news.store import NewsStore
from test_equities import FakeBackend

PASS, FAIL = [], []


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}"
          + (f"   {detail}" if detail else ""))


app = QtWidgets.QApplication(sys.argv)
app.setStyle("Fusion")

from finalterminal.desktop.app import MainWindow, apply_app_font  # noqa: E402

apply_app_font(app)

# --- stores: a copy of the real commodity data, a fake equity feed ------
scratch = Path(tempfile.mkdtemp(prefix="commodex_navbar_"))
# Final Terminal's window reads the lake (the collector holds the DuckDB file).
from finalterminal.data import lake as _lake
from finalterminal.data.store import LakeStore
commodity_store = LakeStore(_lake.load_app_connection("main"))

equity_store = EquityStore(duckdb.connect(":memory:"))
service.refresh(equity_store, ["NVDA", "AAPL", "^GSPC"],
                provider=provider.YahooProvider(backend=FakeBackend(), workers=3),
                period="1y")

# Empty in-memory news and fundamentals stores: the real data/news.duckdb
# and data/fundamentals.duckdb are never opened.
news_store = NewsStore(duckdb.connect(":memory:"))
fund_store = FundamentalsStore(duckdb.connect(":memory:"))
window = MainWindow(store=commodity_store, equity_store=equity_store,
                    news_store=news_store, fund_store=fund_store)
window.resize(1680, 980)
window.show()
app.processEvents()
bar = window.navbar
buttons = bar.buttons


def press(key):
    buttons[key].click()
    app.processEvents()


def lit():
    return sorted(k for k, b in buttons.items() if b.active and k not in ("DOCK", "REFRESH"))


def screen():
    return window.stack.currentWidget()


from PySide6 import QtGui  # noqa: E402

print("\n=== layout ===")
layout = window.centralWidget().layout()
order = [layout.itemAt(i).widget() for i in range(layout.count())]
check("strip sits between banner and command bar",
      order.index(bar) == 1 and window.command_input.parent() is order[2])
expected = ["WEI", "CMDTY",                       # Meridian's strip, left to right
            "DES", "HIST", "DAY", "ANALYSIS",
            "FUND", "EQ", "EQD", "ECO", "NEWS",
            "DOCK", "REFRESH", "HELP"]
check("every key present, in Meridian's order", list(buttons) == expected, str(list(buttons)))
check("F-key hints match the real shortcuts",
      {k: buttons[k].action.hint for k in ("WEI", "DES", "HIST", "DAY", "ANALYSIS",
                                           "NEWS", "FUND", "EQ", "EQD", "HELP")}
      == {"WEI": "F2", "DES": "F4", "HIST": "F5", "DAY": "F6", "ANALYSIS": "F7",
          "NEWS": "F12", "FUND": "F8", "EQ": "F9", "EQD": "F10", "HELP": "F1"})
check("F2-F12 run left to right along the strip, one key each",
      [buttons[k].action.hint for k in expected if buttons[k].action.hint
       and k not in ("DOCK", "REFRESH", "HELP")]
      == [f"F{n}" for n in range(2, 13)],
      str([buttons[k].action.hint for k in expected]))
check("the analysis views carry no F-key of their own",
      all(not b.action.hint for b in window.analysis_buttons.values()))
shortcuts = {s.key().toString(): s for s in window.findChildren(QtGui.QShortcut)}
check("a real shortcut behind every F-key hint",
      all(f"F{n}" in shortcuts for n in range(1, 13)), str(sorted(shortcuts)))
check("MON and S&D are off the strip", "MON" not in buttons and "SD" not in buttons)
check("picker lists each market once (36: no API4Q / API4Y, no GC behind GOLD; PR)",
      bar.instrument_combo.count() == 36, str(bar.instrument_combo.count()))
check("no key takes focus",
      all(b.focusPolicy() == QtCore.Qt.FocusPolicy.NoFocus
          for b in buttons.values()))

print("\n=== opening state ===")
check("opens on WEI", screen() is window.panels["WEI"])
check("WEI lit", lit() == ["WEI"], str(lit()))
check("analysis bar hidden off the analysis views", not window.analysis_bar.isVisible())
check("picker shows API4", bar.instrument_combo.currentData() == "API4")
check("detail key labelled with the loaded symbol",
      buttons["EQD"].label == "NVDA")

print("\n=== commodity keys ===")
for key in ("CMDTY", "DES", "HIST", "DAY", "NEWS", "FUND", "ECO"):
    press(key)
    check(f"{key} key opens {key}",
          screen() is window.panels[key] and lit() == [key],
          f"lit={lit()} status={window.last_status[:40]}")

print("\n=== ANALYSIS ===")
press("ANALYSIS")
check("ANALYSIS opens the curve first", screen() is window.panels["CRV"]
      and lit() == ["ANALYSIS"], f"lit={lit()}")
check("the analysis bar shows over it", window.analysis_bar.isVisible())
for key in ("SPD", "SEAS", "NETBACK", "CRV"):
    window.analysis_buttons[key].click()
    app.processEvents()
    check(f"the {key} toggle opens {key}, ANALYSIS stays lit",
          screen() is window.panels[key] and lit() == ["ANALYSIS"]
          and window.analysis_buttons[key].active, f"lit={lit()}")
window.analysis_buttons["SEAS"].click()
press("DES")
check("analysis bar hides on DES", not window.analysis_bar.isVisible())
press("ANALYSIS")
check("ANALYSIS returns to the last view used", screen() is window.panels["SEAS"])
shortcuts["F7"].activated.emit()
app.processEvents()
check("F7 again steps to the next view", screen() is window.panels["NETBACK"])
shortcuts["F7"].activated.emit()
app.processEvents()
check("and wraps round to the curve", screen() is window.panels["CRV"])
for key, target in (("F2", "WEI"), ("F3", "CMDTY"), ("F4", "DES"), ("F5", "HIST"),
                    ("F6", "DAY"), ("F8", "FUND"), ("F11", "ECO"), ("F12", "NEWS")):
    shortcuts[key].activated.emit()
    app.processEvents()
    check(f"{key} opens {target}", screen() is window.panels[target], window.last_status[:40])
window.command_input.setText("API2-API4 SPD")
window._on_command_entered()
app.processEvents()
check("typed SPD lands in ANALYSIS", lit() == ["ANALYSIS"]
      and window.analysis_buttons["SPD"].active)
spd = window.panels["SPD"]
check("SPD has no Obs column", "Obs" not in [c.header for c in spd.MATRIX])
spd.matrix_table.selectRow(2)
app.processEvents()
pair = spd._matrix.iloc[2]
check("clicking a spread draws it",
      spd.chart.title_label.text().startswith(f"{pair['leg_a']} - {pair['leg_b']}"),
      spd.chart.title_label.text())
window.command_input.setText("API4 DES")
window._on_command_entered()
app.processEvents()
check("DES draws a year of the front price",
      "last 12 months" in window.panels["DES"].history_chart.title_label.text())

window.command_input.setFocus()
app.processEvents()
press("HIST")
check("pressing a key leaves focus in the command bar",
      window.command_input.hasFocus() or app.focusWidget() is window.command_input)

print("\n=== instrument picker ===")
def pick(key):
    index = bar.instrument_combo.findData(key)
    bar.instrument_combo.activated.emit(index)
    app.processEvents()

window.goto("CRV")
pick("NEWC")
check("on CRV, picking NEWC re-runs CRV for NEWC",
      screen() is window.panels["CRV"]
      and window.last_status.startswith("CRV  NEWC"), window.last_status[:40])
check("picker follows", bar.instrument_combo.currentData() == "NEWC")

window.run_command(Command(function="HIST", legs=["API4"], args=["5"]))
app.processEvents()
pick("API2")
check("on HIST 5, picking API2 keeps the 5-year window",
      window.last_status.startswith("HIST  API2") and "5Y" in window.last_status,
      window.last_status[:40])

press("WEI")
pick("BRN")
check("from WEI, picking opens DES for it",
      screen() is window.panels["DES"] and window.current_instrument == "BRN",
      window.last_status[:40])

print("\n=== typed commands keep the strip in sync ===")
window.command_input.setText("API2 HIST")
window._on_command_entered()
app.processEvents()
check("typed API2 HIST lights HIST", lit() == ["HIST"], str(lit()))
check("typed API2 HIST moves the picker",
      bar.instrument_combo.currentData() == "API2")

print("\n=== equity keys ===")
press("EQ")
check("EQ opens the dashboard",
      screen() is window.equity_dashboard and lit() == ["EQ"], str(lit()))
press("EQD")
check("detail key opens the loaded symbol",
      screen() is window.equity_detail
      and window.last_status.startswith("EQD  NVDA"), window.last_status[:30])
check("EQD lit", lit() == ["EQD"], str(lit()))
window.command_input.setText("AAPL")
window._on_command_entered()
app.processEvents()
check("typing AAPL relabels the detail key", buttons["EQD"].label == "AAPL")

print("\n=== home (WEI) and back (Esc) ===")
window.goto("CRV")
window.goto("SEAS")
window.goto("HIST")
window.go_back()
check("Esc returns to the previous screen",
      screen() is window.panels["SEAS"], window.last_status[:30])
press("EQ")
press("WEI")
check("WEI from an equity screen goes home",
      screen() is window.panels["WEI"] and lit() == ["WEI"])
check("home clears the back-stack", len(window.history) == 0, str(len(window.history)))
window.go_back()
check("Esc at home stays home", screen() is window.panels["WEI"])

print("\n=== utility keys ===")
press("HELP")
check("HELP opens help and lights", screen() is window.panels["HELP"]
      and lit() == ["HELP"])

press("DOCK")
check("DOCK shows the dock", window.dock_monitor.isVisible())
check("DOCK lit while shown", buttons["DOCK"].active)
check("dock populated on first show",
      window.dock_panel.model.rowCount() > 0,
      str(window.dock_panel.model.rowCount()))
press("DOCK")
check("DOCK hides it again", not window.dock_monitor.isVisible()
      and not buttons["DOCK"].active)

calls = []
window.refresh_current = lambda: calls.append(1)
press("REFRESH")
check("REFRESH calls the section-aware refresh", calls == [1])
bar.set_refreshing(True)
check("REFRESH lights while running", buttons["REFRESH"].active)
bar.set_refreshing(False)
check("and clears", not buttons["REFRESH"].active)

print("\n=== a new publish ===")
from finalterminal.desktop import lake_mode  # noqa: E402

asked = []
window._ask_collector = lambda what=None: asked.append(what)
del window.refresh_current                    # the stand-in above
window.show_equity_detail("NVDA"); window.refresh_current()
window.goto("CRV"); window.refresh_current()
check("Ctrl+R asks the collector - for the one stock on its own screen",
      asked == [{"equity_symbol": "NVDA"}, None], str(asked))

real_version, real_connections = lake_mode.lake.lake_version, lake_mode.connections
lake_mode.lake.lake_version = lambda: 1.0
watcher = window.lake_watcher = lake_mode.LakeWatcher(window)
watcher.timer.stop()
watcher.failed.connect(window._on_reload_failed)
watcher.reloaded.connect(window._on_lake_reloaded)


def reload_once():
    watcher.check()
    clock = QtCore.QElapsedTimer(); clock.start()
    while watcher._busy and clock.elapsed() < 60000:
        app.processEvents()
    app.processEvents()


def broken():
    raise OSError("file in use")


lake_mode.lake.lake_version = lambda: 2.0
lake_mode.connections = broken
reload_once()
check("a reload that fails says so and is tried again",
      "file in use" in window.last_status and watcher.version == 1.0, window.last_status)
lake_mode.connections = real_connections
window._show_collector = lambda: None
window.coverage_label.setText("old")
reload_once()
check("the next one loads, and the banner's date moves with it",
      watcher.version == 2.0 and "through" in window.coverage_label.text(), window.coverage_label.text())
check("the screen on show is still CRV", screen() is window.panels["CRV"])
lake_mode.lake.lake_version = real_version

print("\n=== narrow windows ===")
full = sum(b.sizeHint().width() for b in buttons.values())
tight = sum(b.minimumSizeHint().width() for b in buttons.values())
check("keys can shed their hints to fit", tight < full, f"{tight} < {full}")
window.resize(1180, 800)
app.processEvents()
check("a 1180px window still lays out every key",
      all(b.isVisible() and b.width() >= b.minimumSizeHint().width()
          for b in buttons.values()))
window.resize(1680, 980)
app.processEvents()

print("\n=== branding ===")
from PySide6 import QtGui  # noqa: E402

from finalterminal.desktop import branding  # noqa: E402

sizes = sorted(s.width() for s in window.windowIcon().availableSizes())
check("the window carries the Meridian icon at every size",
      sizes == list(branding.ICON_SIZES), str(sizes))
mark = window.findChild(QtWidgets.QLabel, "brandMark")
check("the banner shows the mark", mark is not None and not mark.pixmap().isNull())
reader = QtGui.QImageReader(str(branding.ICO_PATH))
check("meridian.ico holds all seven sizes, for a shortcut",
      reader.imageCount() == len(branding.ICON_SIZES), str(reader.imageCount()))
check("the taskbar identity is claimed on Windows",
      branding.set_app_id() == (sys.platform == "win32"))

print("\n=== screenshot ===")
window.goto("CRV")
# Written to the temp dir, not tests/: the project lives in OneDrive
# and a generated image has no business syncing.
out = Path(tempfile.gettempdir()) / "commodex_navbar_top.png"
shot = window.grab(QtCore.QRect(0, 0, window.width(), 130))
shot.save(str(out))
check("strip painted", out.stat().st_size > 3000, f"{out.stat().st_size} bytes")
print(f"   saved {out}")

window.close()
commodity_store.close()
shutil.rmtree(scratch, ignore_errors=True)

print("\n" + "=" * 60)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
for name in FAIL:
    print("  FAILED:", name)
sys.exit(1 if FAIL else 0)
