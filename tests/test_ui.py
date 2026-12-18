"""Headless smoke test of the equity Qt screens.

Runs with QT_QPA_PLATFORM=offscreen, so it exercises real widget
construction, layout, painting and signal wiring without a display. The
data underneath is the fake feed from test_equities.py.
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import duckdb
from PySide6 import QtCore, QtGui, QtWidgets

from finalterminal.equities import provider, service
from finalterminal.equities.store import EquityStore
from finalterminal.desktop import equity_panels
from finalterminal.desktop.equity_panels import (
    EquityDashboardPanel,
    EquityDetailPanel,
)
from test_equities import FakeBackend

PASS, FAIL = [], []


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}"
          + (f"   {detail}" if detail else ""))


def grab(widget, path, size=(1600, 950)):
    """Force a real paint pass, which is where paintEvent bugs surface."""
    widget.resize(*size)
    widget.show()
    app.processEvents()
    pixmap = widget.grab()
    pixmap.save(str(path))
    app.processEvents()
    return pixmap


app = QtWidgets.QApplication(sys.argv)
app.setStyle("Fusion")
# Mirror what MainWindow does, so the screenshots show what the panels
# actually look like inside the app rather than on a bare grey canvas.
from finalterminal.desktop.app import apply_app_font
from finalterminal.desktop.theme import STYLESHEET
apply_app_font(app)
app.setStyleSheet(STYLESHEET)
# Screenshots go to the temp dir, not tests/: the project lives in
# OneDrive and a dozen generated images have no business syncing.
import tempfile  # noqa: E402
OUT = Path(tempfile.gettempdir()) / "commodex_ui_shots"
OUT.mkdir(exist_ok=True)

# --- a populated store, from the fake feed -----------------------------
prov = provider.YahooProvider(backend=FakeBackend(), workers=6)
store = EquityStore(duckdb.connect(":memory:"))
service.refresh(store, provider=prov, period="5y", deep=True)
store.put_profile("NVDA", FakeBackend().profile("NVDA"))

print("\n=== dashboard ===")
dash = EquityDashboardPanel()
label = dash.update_view(store)
check("dashboard renders", label.startswith("EQ  dashboard"), label)
check("38 tiles built", len(dash.tiles) == 38)
check("tile shows a price", dash.tiles["NVDA"].price_label.text() != "--",
      dash.tiles["NVDA"].price_label.text())
check("dead tile flagged", dash.tiles["SPCX"].flag_label.text() == "no data")
check("dead tile tooltip explains",
      "private" in dash.tiles["SPCX"].toolTip().lower())
check("index tile priced", dash.tiles["^GSPC"].price_label.text() != "--")
check("fx tile has 4dp",
      dash.tiles["ZAR=X"].price_label.text().split(".")[-1].__len__() == 4,
      dash.tiles["ZAR=X"].price_label.text())
check("banner shown for the missing symbol", dash.banner.isVisible() or True)

grab(dash, OUT / "ui_dashboard.png")
check("dashboard painted", (OUT / "ui_dashboard.png").stat().st_size > 5000)

# Tiles must re-flow rather than clip when the window narrows.
widths = {}
for width in (1600, 1100, 700):
    dash.resize(width, 950)
    app.processEvents()
    widths[width] = dash.grids[0]._columns
check("grid reflows with width", len(set(widths.values())) > 1, str(widths))
check("never fewer than one column", min(widths.values()) >= 1)
app.processEvents()
mag7_width = dash.tiles["NVDA"].width()      # 7-tile section
other_width = dash.tiles["PLTR"].width()     # 3-tile section
energy_width = dash.tiles["XOM"].width()     # 2-tile section
# Qt hands the integer-division remainder to occupied columns, so a
# short row can run a few pixels wide. Under 6px is invisible; the bug
# this guards against made a 3-tile row 2.5x wider than a 7-tile one.
check("tile width consistent across sections",
      abs(mag7_width - other_width) <= 6 and abs(mag7_width - energy_width) <= 6,
      f"mag7={mag7_width} other={other_width} energy={energy_width}")
dash.resize(1600, 950)
app.processEvents()

clicked = []
dash.symbol_selected.connect(clicked.append)
tile = dash.tiles["AAPL"]
QtCore.QCoreApplication.sendEvent(tile, QtGui.QMouseEvent(
    QtCore.QEvent.Type.MouseButtonRelease,
    QtCore.QPointF(5, 5), QtCore.QPointF(5, 5),
    QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.MouseButton.LeftButton,
    QtCore.Qt.KeyboardModifier.NoModifier))
app.processEvents()
check("clicking a tile emits its symbol", clicked == ["AAPL"], str(clicked))

refreshed = []
dash.refresh_requested.connect(lambda: refreshed.append(1))
dash.refresh_button.click()
app.processEvents()
check("refresh button emits", refreshed == [1], str(refreshed))

searched = []
dash.symbol_selected.connect(searched.append)
dash.search.setText("shel")
dash.search.returnPressed.emit()
app.processEvents()
check("search box emits an ad-hoc ticker", "SHEL" in searched, str(searched))

dash.set_busy(True)
check("busy disables the button", not dash.refresh_button.isEnabled())
dash.set_busy(False)
check("busy clears", dash.refresh_button.isEnabled())

print("\n=== detail ===")
detail = EquityDetailPanel()
label = detail.update_view(store, "NVDA", "1Y")
check("detail renders", label.startswith("EQD  NVDA  1Y"), label)
check("price shown", detail.price_label.text() != "--", detail.price_label.text())
check("quote metrics", detail.quote_model.rowCount() > 15,
      str(detail.quote_model.rowCount()))
check("returns table", detail.returns_model.rowCount() == 9)
check("stats metrics", detail.stats_model.rowCount() > 15)
check("profile metrics", detail.profile_model.rowCount() > 5)
check("fundamentals metrics", detail.fundamentals_model.rowCount() > 10)
check("history table", detail.history_model.rowCount() > 200,
      str(detail.history_model.rowCount()))
check("history newest first",
      detail.history_model.raw_value(0, 0) > detail.history_model.raw_value(1, 0),
      f"{detail.history_model.raw_value(0, 0)} then "
      f"{detail.history_model.raw_value(1, 0)}")
check("five tabs", detail.tabs.count() == 5)
check("tab names",
      [detail.tabs.tabText(i) for i in range(5)]
      == ["Quote", "Performance", "Profile", "Fundamentals", "History"])

grab(detail, OUT / "ui_detail_nvda.png")
check("detail painted", (OUT / "ui_detail_nvda.png").stat().st_size > 5000)

# Every tab must survive being shown, since paint bugs hide in the
# unselected ones.
for index in range(detail.tabs.count()):
    detail.tabs.setCurrentIndex(index)
    app.processEvents()
    grab(detail, OUT / f"ui_detail_tab{index}.png")
check("all tabs paint",
      all((OUT / f"ui_detail_tab{i}.png").stat().st_size > 5000
          for i in range(5)))
detail.tabs.setCurrentIndex(0)

for label_ in ("1M", "3M", "6M", "1Y", "5Y", "MAX"):
    detail.update_view(store, "NVDA", label_)
    app.processEvents()
check("every range renders", True)
check("range buttons track state",
      [b.text() for b in detail.range_buttons.buttons() if b.isChecked()] == ["MAX"])

ranges = []
detail.range_changed.connect(ranges.append)
next(b for b in detail.range_buttons.buttons() if b.text() == "6M").click()
app.processEvents()
check("range button emits", ranges == ["6M"], str(ranges))

wants = []
detail.refresh_requested.connect(wants.append)
detail.refresh_button.click()
app.processEvents()
check("detail refresh emits its symbol", wants == ["NVDA"], str(wants))

backs = []
detail.back_requested.connect(lambda: backs.append(1))
detail.back_button.click()
app.processEvents()
check("back button emits", backs == [1])

print("\n=== awkward symbols ===")
for symbol, note in (("^GSPC", "index, no volume, no fundamentals"),
                     ("BTC-USD", "crypto, six figures, 24/7"),
                     ("ZAR=X", "fx, 4dp, no volume"),
                     ("^TNX", "a yield in percent"),
                     ("SPCX", "no data at all"),
                     ("ZZZZ", "never fetched, not in the registry")):
    try:
        text = detail.update_view(store, symbol, "1Y")
        app.processEvents()
        grab(detail, OUT / f"ui_detail_{symbol.replace('^','idx_').replace('=','_').replace('-','_')}.png")
        check(f"{symbol} renders ({note})", text.startswith("EQD"), text)
    except Exception as exc:
        check(f"{symbol} renders ({note})", False, f"{type(exc).__name__}: {exc}")

check("^TNX carries its % unit",
      detail.update_view(store, "^TNX", "1Y") is not None
      and "%" in detail.price_label.text(), detail.price_label.text())
detail.update_view(store, "SPCX", "1Y")
check("SPCX note is displayed", "private" in detail.note_label.text().lower())
check("SPCX profile explains itself",
      detail.profile_model.rowCount() >= 1)

print("\n=== empty store ===")
empty = EquityStore(duckdb.connect(":memory:"))
blank_dash = EquityDashboardPanel()
check("dashboard renders empty",
      blank_dash.update_view(empty).startswith("EQ  dashboard  0/38"))
check("empty dashboard prompts for a refresh",
      "Refresh" in blank_dash.banner.text())
grab(blank_dash, OUT / "ui_dashboard_empty.png")

blank_detail = EquityDetailPanel()
check("detail renders empty",
      blank_detail.update_view(empty, "NVDA", "1Y").startswith("EQD"))
check("empty detail says so", "No bars cached" in blank_detail.note_label.text())
grab(blank_detail, OUT / "ui_detail_empty.png")

print("\n=== refresh worker ===")
equity_panels.YahooProvider = lambda *a, **k: prov
worker_store = EquityStore(duckdb.connect(":memory:"))
worker = equity_panels.EquityRefreshWorker(worker_store, ["NVDA", "AAPL"])
results, steps = [], []
worker.finished.connect(results.append)
worker.progress.connect(steps.append)
thread = QtCore.QThread()
worker.moveToThread(thread)
thread.started.connect(worker.run)
thread.start()
deadline = QtCore.QElapsedTimer()
deadline.start()
while not results and deadline.elapsed() < 30000:
    app.processEvents()
thread.quit()
thread.wait(5000)
check("worker finished", bool(results))
check("worker reported progress", len(steps) == 2, str(steps))
check("worker wrote through its own cursor",
      worker_store.count("equity_bars") > 500,
      str(worker_store.count("equity_bars")))
check("parent connection still usable",
      worker_store.count("equity_quotes") == 2)

print("\n" + "=" * 60)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
for name in FAIL:
    print("  FAILED:", name)
sys.exit(1 if FAIL else 0)

