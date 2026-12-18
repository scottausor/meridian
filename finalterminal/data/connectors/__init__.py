"""Connector registry.

Mirrors the old `scrapers/__init__.py` (now `0ld/scrapers/`) SCRAPERS dict so the lookup
pattern the terminal already used still applies: an Instrument names a
`source`, and that key resolves to a connector instance here.
"""
from .base import (
    CURVE_HISTORY_COLUMNS,
    STANDARD_COLUMNS,
    CurveHistoryConnector,
    DataConnector,
    QuoteConnector,
)
from .esignal import ESignalConnector
from .excel_curves import ExcelCurveConnector, load_future_curve_history
from .legacy_sqlite import LegacySQLiteConnector
from .yahoo_history import (
    YahooHistoryConnector,
    closes_to_opens,
    parse_contract,
    repair_recent,
)

QUOTE_CONNECTORS: dict[str, QuoteConnector] = {
    "esignal": ESignalConnector(),
}

CURVE_CONNECTORS: dict[str, CurveHistoryConnector] = {
    "excel_curves": ExcelCurveConnector(),
    "yahoo": YahooHistoryConnector(),
}

__all__ = [
    "CURVE_HISTORY_COLUMNS",
    "STANDARD_COLUMNS",
    "CurveHistoryConnector",
    "DataConnector",
    "QuoteConnector",
    "ESignalConnector",
    "ExcelCurveConnector",
    "LegacySQLiteConnector",
    "YahooHistoryConnector",
    "closes_to_opens",
    "parse_contract",
    "repair_recent",
    "load_future_curve_history",
    "QUOTE_CONNECTORS",
    "CURVE_CONNECTORS",
]
