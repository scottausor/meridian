"""Supply & demand: the McCloskey trade workbooks and the SD screen.

The workbooks are built here in McCloskey's layout - a title row that
itself ends in "country", the units, the header, partner "Total" rows
and coal's "All coal" Total - with numbers chosen so every sum is
checkable by eye. In-memory DuckDB; no network, the real supply-demand/
folder never touched.

    python tests/test_sd.py
"""
import os
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

import duckdb
import openpyxl
import pandas as pd

from finalterminal.core.command import parse
from finalterminal.fundamentals import trade
from finalterminal.fundamentals.store import FundamentalsStore

PASS, FAIL = [], []
TMP = Path(tempfile.mkdtemp(prefix="commodex_sd_"))
MONTHS = pd.date_range("2024-01-01", "2026-08-01", freq="MS")


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}"
          + (f"   {detail}" if detail else ""))


def sheet(book, title, kind, rows, periods, typed=True, yearly=False):
    """McCloskey's layout: Contents link, source, blank, title, units, header, rows."""
    ws = book.create_sheet(title)
    ws.append(["Contents"])
    ws.append(["Source: Global Trade Tracker"])
    ws.append([])
    ws.append([f"Coal {kind.lower()} by type and source country"])     # ends in "country"
    ws.append(["(Tonnes) ", None, None, "Data availability"])
    reporter = "Import country" if kind == "Imports" else "Export country"
    header = [reporter, "Partner country"] + (["Coal type"] if typed else []) + ["First", "Last"]
    ws.append(header + [p.year if yearly else p.to_pydatetime() for p in periods])
    for reporter_name, partner, product, first, last, values in rows:
        lead = [reporter_name, partner] + ([product] if typed else [])
        ws.append(lead + [first, last] + list(values))
    for _ in range(3):
        ws.append([None])              # trailing blank rows, as Excel reports them


def coal_workbook(path: Path, scale: float = 1.0) -> None:
    """China imports thermal + met from five origins; India; a stale Russia export."""
    book = openpyxl.Workbook()
    book.active.title = "Contents"
    n = len(MONTHS)
    first, last = MONTHS[0].to_pydatetime(), MONTHS[-1].to_pydatetime()
    origins = {"Indonesia": 10.0, "Australia": 6.0, "Russia": 5.0, "Mongolia": 4.0,
               "Canada": 1.0, "Colombia": 0.5, "Philippines": 0.25, "Laos": 0.1}
    rows = []
    for product, share in (("Thermal (bituminous)", 0.7), ("Metallurgical", 0.3)):
        total = 0.0
        for origin, mt in origins.items():
            v = mt * share * 1e6 * scale
            total += v
            rows.append(("China", origin, product, first, last, [v] * n))
        rows.append(("China", "Total", product, first, last, [total] * n))
    china_all = sum(origins.values()) * 1e6 * scale
    rows.append(("China", "Total", "All coal", first, last, [china_all] * n))
    rows += [("India", "Indonesia", "Thermal (bituminous)", first, last, [8e6] * n),
             ("India", "Total", "Thermal (bituminous)", first, last, [8e6] * n),
             ("India", "Total", "All coal", first, last, [8e6] * n),
             # A blank and a zero: neither is stored.
             ("Japan", "Australia", "Thermal (bituminous)", first, last, [""] + [0] * (n - 1)),
             ("Japan", "Total", "Thermal (bituminous)", first, last, [3e6] * n),
             ("Japan", "Total", "All coal", first, last, [3e6] * n)]
    sheet(book, "Imports (months)", "Imports", rows, MONTHS)
    years = pd.date_range("2024-01-01", "2025-01-01", freq="YS")
    sheet(book, "Imports (years)", "Imports", [
        ("China", "Indonesia", "Thermal (bituminous)", "2024", "2025", [84e6, 84e6]),
        ("China", "Total", "Thermal (bituminous)", "2024", "2025", [84e6, 84e6])], years,
        yearly=True)
    old = pd.date_range("2021-01-01", "2022-12-01", freq="MS")
    sheet(book, "Exports (months)", "Exports", [
        ("Russia", "China", "Thermal (bituminous)", old[0].to_pydatetime(),
         old[-1].to_pydatetime(), [20e6] * len(old)),
        ("Russia", "Total", "Thermal (bituminous)", old[0].to_pydatetime(),
         old[-1].to_pydatetime(), [20e6] * len(old)),
        ("Indonesia", "China", "Thermal (bituminous)", first, last, [""] * len(old) + [10e6] * n),
        ("Indonesia", "Total", "Thermal (bituminous)", first, last, [""] * len(old) + [10e6] * n)],
        old.append(MONTHS))
    book.save(path)


def petcoke_workbook(path: Path) -> None:
    book = openpyxl.Workbook()
    book.active.title = "Contents"
    first, last = MONTHS[0].to_pydatetime(), MONTHS[-1].to_pydatetime()
    for product, v in (("Non-calcined", 2e5), ("Calcined", 5e4)):
        sheet(book, f"{product} Imports (months)", "Imports", [
            ("India", "United States", None, first, last, [v] * len(MONTHS)),
            ("India", "Total", None, first, last, [v] * len(MONTHS))], MONTHS, typed=False)
    book.save(path)


def memory_store() -> FundamentalsStore:
    return FundamentalsStore(duckdb.connect(":memory:"))


folder = TMP / "supply-demand"
(folder / "Coal").mkdir(parents=True)
(folder / "Petcoke").mkdir()
coal_path = folder / "Coal" / "coal_trade_data_0_11.xlsx"
coal_workbook(coal_path)
petcoke_workbook(folder / "Petcoke" / "petroleum_coke_trade_data_11.xlsx")


print("\n=== reading a workbook ===")
flows, cover = trade.read_workbook(coal_path, trade.TRADE_DATASETS["coal"])
check("the title row ending in 'country' is not taken for the header",
      set(flows["reporter"]) >= {"China", "India"})
check("monthly and yearly sheets, imports and exports",
      set(zip(flows["flow"], flows["freq"])) == {("imports", "M"), ("imports", "Y"),
                                                  ("exports", "M")})
check("blanks and zeros are not stored",
      flows[(flows["reporter"] == "Japan") & (flows["partner"] == "Australia")].empty)
check("trailing blank rows ignored, periods are first-of-month dates",
      flows["period"].map(lambda d: d.day).eq(1).all() and flows["reporter"].notna().all())
check("coverage per reporter: first and last month",
      cover.set_index(["flow", "freq", "reporter"]).loc[("exports", "M", "Russia"), "last"]
      == date(2022, 12, 1))
pet_flows, _ = trade.read_workbook(folder / "Petcoke" / "petroleum_coke_trade_data_11.xlsx",
                                   trade.TRADE_DATASETS["petcoke"])
check("petcoke: the product comes from the sheet name",
      set(pet_flows["product"]) == {"Non-calcined", "Calcined"})

print("\n=== scanning the folder ===")
store = memory_store()
result = trade.scan(store, folder=folder)
check("both datasets found and imported; the others reported missing",
      set(result.imported) == {"coal", "petcoke"}
      and set(result.missing) == {"lng", "metcoke"} and result.ok, result.summary())
check("an unchanged folder is not re-read",
      trade.scan(store, folder=folder).unchanged == ["coal", "petcoke"])
newer = folder / "Coal" / "coal_trade_data_0_12.xlsx"
time.sleep(1.1)
coal_workbook(newer, scale=2.0)
check("next month's download beside last month's: the newest is read",
      trade.find_workbook("coal", folder) == newer)
again = trade.scan(store, folder=folder)
check("... and replaces the dataset, not adds to it",
      "coal" in again.imported and store.conn.execute(
          "SELECT count(*) FROM trade_files WHERE dataset = 'coal'").fetchone()[0] == 1)
newer.unlink()
trade.scan(store, folder=folder)

print("\n=== reading it back ===")
check("products: the all-products one first, coal types in desk order",
      trade.products(store, "coal")[:3] == ["All coal", "Thermal (bituminous)", "Metallurgical"]
      and trade.products(store, "petcoke") == ["All petcoke", "Non-calcined", "Calcined"])
ranking = trade.reporters(store, "coal", "imports", "All coal")
check("importers ranked by their last 12 months: China, India, Japan",
      list(ranking["reporter"]) == ["China", "India", "Japan"]
      and ranking.iloc[0]["volume"] == 12 * 26.85e6, str(ranking.iloc[0]["volume"]))
exporters = trade.reporters(store, "coal", "exports", "Thermal (bituminous)")
check("a reporter that stopped (Russia, Dec 2022) is ranked on its own last year, "
      "with its last month",
      pd.Timestamp(exporters.set_index("reporter").loc["Russia", "last"]) == pd.Timestamp("2022-12-01")
      and pd.Timestamp(exporters.set_index("reporter").loc["Indonesia", "last"])
      == pd.Timestamp("2026-08-01"))
partners, total = trade.flows(store, "coal", "imports", "M", "China", "All coal")
check("all coal by origin is the sum of the types: Indonesia 10 Mt a month",
      partners["Indonesia"].iloc[-1] == 10e6)
check("the total comes from the Total rows, never doubled by 'All coal'",
      total.iloc[-1] == 26.85e6 and "Total" not in partners.columns, str(total.iloc[-1]))
thermal, thermal_total = trade.flows(store, "coal", "imports", "M", "China",
                                     "Thermal (bituminous)")
check("one type: thermal is 70%", abs(thermal["Indonesia"].iloc[-1] - 7e6) < 1e-6)
stacked = trade.stack(partners, total, ["Indonesia", "Australia"])
check("Others = total less the partners shown",
      list(stacked.columns) == ["Indonesia", "Australia", "Others"]
      and abs(stacked["Others"].iloc[-1] - 10.85e6) < 1e-3)
check("partners ranked by volume", trade.ranked_partners(partners)[:3]
      == ["Indonesia", "Australia", "Russia"])
pet, pet_total = trade.flows(store, "petcoke", "imports", "M", "India", "All petcoke")
check("all petcoke = non-calcined + calcined", pet_total.iloc[-1] == 2.5e5)
yearly, _ = trade.flows(store, "coal", "imports", "Y", "China", "Thermal (bituminous)")
check("yearly sheets kept as years", list(yearly.index.year) == [2024, 2025])

print("\n=== the command line ===")
cmd = parse("SD COAL IMPORTS CHINA")
check("SD COAL IMPORTS CHINA", cmd.function == "SD" and cmd.legs == []
      and cmd.args == ["COAL", "IMPORTS", "CHINA"], f"{cmd.function} {cmd.legs} {cmd.args}")
check("TRADE and S&D are SD", parse("TRADE").function == "SD" and parse("S&D").function == "SD")

print("\n=== the SD screen ===")
from PySide6 import QtCore, QtWidgets

app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
from finalterminal.desktop.sd_panel import SupplyDemandPanel

settings = QtCore.QSettings(str(TMP / "sd.ini"), QtCore.QSettings.Format.IniFormat)
panel = SupplyDemandPanel(store, settings=settings)
spoken = []
panel.status.connect(spoken.append)
label = panel.update_view(store, None, [], ["COAL", "IMPORTS", "CHINA", "MONTHLY", "2"])
check("SD COAL IMPORTS CHINA MONTHLY 2", panel.reporter == "China" and panel.freq == "M"
      and panel.window == "2Y" and "China imports" in label, label)
check("the top importers are buttons", list(panel.reporter_buttons) == ["China", "India", "Japan"])
check("the six biggest origins get a colour, the rest are Others",
      [panel.partner_list.item(i).checkState() == QtCore.Qt.CheckState.Checked
       for i in range(panel.partner_list.count())] == [True] * 6 + [False] * 2)
frame = panel.chart._frame
check("the chart: 24 months, six origins + Others", len(frame) == 24
      and list(frame.columns)[-1] == "Others" and len(frame.columns) == 7
      and abs(frame.iloc[-1].sum() - 26.85) < 1e-9, str(frame.iloc[-1].sum()))
check("in Mt, where a month reaches a million tonnes", panel.chart._unit == "Mt")
table = panel.table_model._frame.set_index("partner")
check("the table: latest month, a year ago, YoY and YTD",
      table.loc["Total", "latest"] == 26.85 and table.loc["Total", "yoy"] == 0.0
      and abs(table.loc["Total", "ytd"] - 8 * 26.85) < 1e-9)
indonesia = panel.partner_list.item(0)
indonesia.setCheckState(QtCore.Qt.CheckState.Unchecked)
check("unticking Indonesia moves it into Others",
      "Indonesia" not in panel.chart._frame.columns
      and abs(panel.chart._frame["Others"].iloc[-1] - (10 + 0.35)) < 1e-9)
panel._top_partners()
check("Top 6 resets the selection", "Indonesia" in panel.chart._frame.columns)
panel.product_combo.setCurrentText("Metallurgical")
panel._on_product()
check("a coal type: met only", abs(panel.chart._frame.iloc[-1].sum() - 26.85 * 0.3) < 1e-9)
panel.update_view(store, None, [], ["YEARLY"])
check("met has no yearly figures here: says so, and the table is cleared",
      panel.table_model.rowCount() == 0)
panel.update_view(store, None, [], ["MONTHLY"])
panel.product_combo.setCurrentText("All coal")
panel._on_product()
panel._on_flow("exports")
check("EXPORTS: the exporters, Russia listed with its last month but not a top button",
      "Indonesia" in panel.reporter_buttons and "Russia" not in panel.reporter_buttons and any(
          "Russia  (to Dec 2022)" == panel.reporter_combo.itemText(i)
          for i in range(panel.reporter_combo.count())), str(list(panel.reporter_buttons)))
panel.update_view(store, None, [], ["IMPORTS", "CHINA", "YEARLY", "ALL"])
headers = [c.header for c in panel.table_model.columns]
check("YEARLY: 2025 against 2024 - a complete year, not 'YTD'",
      panel.freq == "Y" and headers[1].startswith("2025 ") and "YTD" not in headers[1], headers[1])
reopened = SupplyDemandPanel(store, settings=settings)
check("the choices stick", reopened.freq == "Y" and reopened.window == "ALL"
      and reopened.flow == "imports")
empty = SupplyDemandPanel(memory_store())
label = empty.update_view(None, None, [], ["LNG"])
check("nothing imported: says how to get it", "not imported" in label, label)

print("\n" + "=" * 60)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
for name in FAIL:
    print("  FAILED:", name)
sys.exit(1 if FAIL else 0)
