"""Headlines from wires, the commodity press and coal-market searches.

Walled off like the equities section: its own DuckDB file
(`data/news.duckdb`) and no imports from the commodity data layer. The
feed list lives in `config/news.yaml`.
"""
from .feeds import Feed, load_feeds
from .service import REFRESH_MINUTES, NewsRefreshResult, refresh, resolve_filter
from .store import NEWS_DB_PATH, NewsStore, NewsStoreLockedError, open_news_store

__all__ = ["Feed", "load_feeds", "REFRESH_MINUTES", "NewsRefreshResult", "refresh",
           "resolve_filter", "NEWS_DB_PATH", "NewsStore", "NewsStoreLockedError",
           "open_news_store"]
