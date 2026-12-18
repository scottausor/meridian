"""Fundamental series - non-price data drawn like prices (HIST, SEAS, FUND).

First dataset: European gas storage from GIE AGSI+, for the EU and each
country. Its own DuckDB file (`data/fundamentals.duckdb`); the names on
the command line live in core/fundamentals.py.
"""
from .service import (
    ImportResult,
    RegionMismatchError,
    SyncResult,
    import_workbook,
    storage_overview,
    sync_storage,
)
from .store import (
    FUND_DB_PATH,
    FundamentalsStore,
    FundamentalsStoreLockedError,
    open_fundamentals_store,
)
from .view import FundamentalView, SeriesMeta

__all__ = ["ImportResult", "RegionMismatchError", "SyncResult", "import_workbook",
           "storage_overview", "sync_storage", "FUND_DB_PATH", "FundamentalsStore",
           "FundamentalsStoreLockedError", "open_fundamentals_store",
           "FundamentalView", "SeriesMeta"]
