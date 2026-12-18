"""Filesystem layout.

COMMODEX lives inside the existing project rather than beside it, so the
legacy SQLite database and the `historical data/` workbooks stay exactly
where they are. Nothing here writes to those paths - they are read-only
sources that get migrated into DuckDB.
"""
from pathlib import Path
from typing import Any

import yaml

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = PACKAGE_ROOT.parent

# Read-only legacy sources, kept for backward compatibility.
LEGACY_SQLITE = PROJECT_ROOT / "data" / "terminal.db"
LEGACY_CURVE_DIR = PROJECT_ROOT / "historical data"

# Subfolders, so COMMODEX's own files can never be confused with - or
# overwrite - the workbooks in LEGACY_CURVE_DIR, which remain read-only;
# `migrate` only reads the top level. (The eSignal open workbooks once
# here, written 2026-09-29 to 2026-10-16, are in `historical data/0ld/`.)
# The Yahoo Finance front-month histories - Spot row only.
YAHOO_HISTORY_DIR = LEGACY_CURVE_DIR / "yahoo"
# One CSV per board with its whole curve history, a row a day - Bloomberg's
# backfill plus every eSignal day (data/curve_files.py). Git-ignored.
CURVES_DIR = LEGACY_CURVE_DIR / "curves"
# And the World Bank's monthly prices (phosphate rock) - data/worldbank.py.
WORLDBANK_DIR = LEGACY_CURVE_DIR / "worldbank"

DATA_DIR = PROJECT_ROOT / "data"
DUCKDB_PATH = DATA_DIR / "finalterminal.duckdb"
EXPORTS_DIR = PROJECT_ROOT / "exports"
CONFIG_DIR = PACKAGE_ROOT / "config"


def load_yaml(name: str) -> dict[str, Any]:
    """Load `finalterminal/config/<name>.yaml`. Returns {} if absent."""
    path = CONFIG_DIR / f"{name}.yaml"
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}
