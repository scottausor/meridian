"""The contract every data source implements.

Two shapes of data flow through this terminal and they are deliberately
kept apart:

  * `QuoteConnector` returns a *board* - one row per dated contract, as
    of now. Prices expire.
  * `CurveHistoryConnector` returns *constant-maturity history* - one row
    per (date, Month+N) point. Nothing expires, so it can be used for
    seasonality, roll-yield history and percentile valuation.

Widened from the original `scrapers/base.py` (now in `0ld/`), whose STANDARD_COLUMNS
contract is preserved verbatim so existing snapshots stay readable.
"""
from abc import ABC, abstractmethod

import pandas as pd

# Unchanged from scrapers/base.py - the legacy SQLite table depends on it.
STANDARD_COLUMNS = [
    "description",
    "symbol",
    "month",
    "last",
    "change",
    "chg_pct",
    "open",
    "high",
    "low",
    "time",
]

CURVE_HISTORY_COLUMNS = ["date", "maturity", "maturity_rank", "last"]


class DataConnector(ABC):
    """Base for anything that supplies data to the terminal."""

    source_name: str = "base"
    description: str = ""

    def available(self) -> bool:
        """Whether this connector can run right now.

        File-backed connectors check the file exists; network connectors
        stay optimistic and let `fetch` raise. The UI uses this to grey
        out sources instead of failing mid-refresh.
        """
        return True


class QuoteConnector(DataConnector):
    """Point-in-time board of dated contracts."""

    @abstractmethod
    def fetch(self, url: str) -> pd.DataFrame:
        """Fetch `url` and return a DataFrame with STANDARD_COLUMNS."""
        raise NotImplementedError


class CurveHistoryConnector(DataConnector):
    """Historical constant-maturity forward curves."""

    @abstractmethod
    def fetch_history(self, instrument_key: str) -> pd.DataFrame:
        """Return a DataFrame with CURVE_HISTORY_COLUMNS."""
        raise NotImplementedError
