"""Confirm the commodity side is exactly as it was.

Checks the store's tables and row counts, that the commodity command
grammar still resolves every ticker and function it used to, and that
importing the equities package does not drag the commodity store in.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import duckdb

PASS, FAIL = [], []


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}"
          + (f"   {detail}" if detail else ""))


print("=== commodity DuckDB store ===")
conn = duckdb.connect(str(ROOT / "data" / "finalterminal.duckdb"), read_only=True)
tables = sorted(r[0] for r in conn.execute(
    "SELECT table_name FROM information_schema.tables").fetchall())
check("tables as expected (daily_opens, yahoo_fronts 2026-09-29; ohlc_bars 09-30)",
      tables == ["curve_history", "daily_opens", "migration_log", "ohlc_bars",
                 "quotes", "yahoo_fronts"], str(tables))
curve = conn.execute("SELECT count(*) FROM curve_history").fetchone()[0]
quotes = conn.execute("SELECT count(*) FROM quotes").fetchone()[0]
check("curve_history populated", curve > 70000, f"{curve:,} rows")
check("quotes populated", quotes > 0, f"{quotes:,} rows")
check("no equity tables leaked in",
      not any(t.startswith("equity") for t in tables))
span = conn.execute(
    "SELECT min(date), max(date) FROM curve_history "
    "WHERE source = 'excel_curves'").fetchone()
check("coal archive span intact", str(span[0]) == "2015-01-01", str(span))
conn.close()

print("\n=== commodity grammar ===")
from finalterminal.core.command import FUNCTIONS, parse
from finalterminal.core.symbols import INSTRUMENTS

check("53 instruments (21 Yahoo 2026-09-29; 12 eSignal metals & ags, World Bank PR 2026-10-02)",
      len(INSTRUMENTS) == 53,
      str(len(INSTRUMENTS)))
check("14 functions registered (DAY, NEWS 2026-09-29; FUND 2026-09-30; SD 2026-10-02)",
      len(FUNCTIONS) == 14,
      str(len(FUNCTIONS)))

cases = [
    ("API4 CRV GO", "CRV", ["API4"]),
    ("API4", "CRV", ["API4"]),
    ("api4 hist 5", "HIST", ["API4"]),
    ("API2-API4 SPD", "SPD", ["API2", "API4"]),
    ("AFR", "CRV", ["API4"]),
    ("RICHARDSBAY", "CRV", ["API4"]),
    ("CL", "CRV", ["WTI"]),
    ("NG", "CRV", ["HH"]),
    ("BRENT SEAS 10", "SEAS", ["BRN"]),
    ("COPPER DES", "DES", ["CU"]),
    ("NETBACK", "NETBACK", ["API4"]),
    ("MON", "MON", ["API4"]),
    ("QUAD", "QUAD", ["API4"]),
]
for text, function, legs in cases:
    result = parse(text, current="API4")
    ok = result.error is None and result.function == function and result.legs == legs
    check(f"parse {text!r}", ok,
          "" if ok else f"got {result.function} {result.legs} {result.error}")

bad = parse("ZZZZ CRV")
check("unknown ticker still errors", bad.error is not None, str(bad.error))

print("\n=== isolation ===")
import subprocess

def subprocess_run_import():
    code = ("import sys; import finalterminal.equities; "
            "leaked = [m for m in ('finalterminal.data.store', "
            "'finalterminal.analytics.curve', 'finalterminal.analytics.summary', "
            "'finalterminal.desktop.panels', 'finalterminal.desktop.app', "
            "'finalterminal.data.connectors.esignal') "
            "if m in sys.modules]; "
            "print('clean' if not leaked else ','.join(leaked))")
    out = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT),
                         capture_output=True, text=True)
    return (out.stdout.strip() or out.stderr.strip())

import finalterminal.equities as eq

check("equities imports without the commodity store",
      "finalterminal.data.store" not in sys.modules)
probe = subprocess_run_import()
check("equities pulls in no commodity data/analytics/UI module",
      probe == "clean", probe)
check("equities has its own database path",
      eq.EQUITIES_DB_PATH.name == "equities.duckdb")
check("equities database is a different file",
      eq.EQUITIES_DB_PATH.name != "commodex.duckdb")

source = (ROOT / "finalterminal" / "equities").rglob("*.py")
offenders = []
for path in source:
    text = path.read_text(encoding="utf-8")
    for banned in ("from ..data", "from ..analytics", "import finalterminal.data"):
        if banned in text:
            offenders.append(f"{path.name}: {banned}")
check("no equities module imports the commodity data layer",
      not offenders, "; ".join(offenders))

print("\n=== core commodity files present ===")
for name in ("finalterminal/core/command.py", "finalterminal/core/symbols.py",
             "finalterminal/data/store.py", "finalterminal/desktop/panels.py",
             "finalterminal/desktop/charts.py", "finalterminal/desktop/theme.py",
             "finalterminal/desktop/models.py", "finalterminal/analytics/curve.py"):
    path = ROOT / name
    check(f"{name} present", path.exists())

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
for name in FAIL:
    print("  FAILED:", name)
sys.exit(1 if FAIL else 0)

