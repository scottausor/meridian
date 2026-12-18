"""Reader for the original `data/terminal.db` SQLite snapshot store.

Strictly read-only. The old PyQt terminal appended a full timestamped
board snapshot on every refresh; those rows are the only tick-level
history that exists before COMMODEX, so they get migrated into DuckDB
rather than abandoned. The file is never written to, so the legacy app
keeps working if you ever run it again.
"""
import sqlite3

import pandas as pd

from ...core.config import LEGACY_SQLITE
from .base import DataConnector


class LegacySQLiteConnector(DataConnector):
    source_name = "legacy_sqlite"
    description = "Original PyQt terminal snapshot database (read-only)"

    def __init__(self, path=None):
        self.path = path or LEGACY_SQLITE

    def available(self) -> bool:
        return self.path.exists()

    def _connect(self) -> sqlite3.Connection:
        # uri=True + mode=ro guarantees we cannot mutate the legacy file.
        return sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)

    def fetch_all(self) -> pd.DataFrame:
        if not self.available():
            return pd.DataFrame()
        with self._connect() as conn:
            return pd.read_sql_query(
                "SELECT * FROM quotes ORDER BY scraped_at, id", conn
            )

    def instruments(self) -> list[str]:
        if not self.available():
            return []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT instrument FROM quotes ORDER BY instrument"
            ).fetchall()
        return [r[0] for r in rows]
