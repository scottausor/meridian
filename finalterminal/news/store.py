"""DuckDB store for headlines - its own file, `data/news.duckdb`.

Separate from `commodex.duckdb` for the same reasons as the equities
store: nothing here can lock or disturb the price data, and a news
refresh from the command line still works while the desktop app polls
the boards.

  `news_items`  one row per article link. `topics` is stored as
                ",COAL,SHIPPING," so a topic filter is a LIKE.
                `title_key` lets one story carried by two feeds (Reuters
                via two searches) show once.
  `news_feeds`  per feed: when it was last tried and last worked, how
                many items it gave, the error if it failed, and the
                ETag / Last-Modified that make the next fetch a cheap 304.
  `news_meta`   the tag version the topics were computed with.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pandas as pd

from ..core.config import DATA_DIR
from . import topics as T

NEWS_DB_PATH = DATA_DIR / "news.duckdb"

SCHEMA = """
CREATE TABLE IF NOT EXISTS news_items (
    id           VARCHAR PRIMARY KEY,
    feed         VARCHAR NOT NULL,
    source       VARCHAR NOT NULL,
    title        VARCHAR NOT NULL,
    title_key    VARCHAR NOT NULL,
    link         VARCHAR NOT NULL,
    summary      VARCHAR,
    topics       VARCHAR NOT NULL,
    published_at TIMESTAMP NOT NULL,
    fetched_at   TIMESTAMP NOT NULL,
    opened_at    TIMESTAMP,
    dated        BOOLEAN NOT NULL DEFAULT TRUE
);
CREATE TABLE IF NOT EXISTS news_feeds (
    feed          VARCHAR PRIMARY KEY,
    last_attempt  TIMESTAMP,
    last_success  TIMESTAMP,
    items         INTEGER,
    error         VARCHAR,
    etag          VARCHAR,
    last_modified VARCHAR
);
CREATE TABLE IF NOT EXISTS news_meta (
    key   VARCHAR PRIMARY KEY,
    value VARCHAR
);
"""

ITEM_COLUMNS = ["id", "feed", "source", "title", "title_key", "link", "summary",
                "topics", "published_at", "fetched_at", "opened_at", "dated"]


class NewsStoreLockedError(RuntimeError):
    """news.duckdb is open for writing in another process."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def encode_topics(codes) -> str:
    return "," + ",".join(codes) + "," if codes else ","


def decode_topics(value: str | None) -> list[str]:
    return [c for c in (value or "").split(",") if c]


class NewsStore:
    def __init__(self, conn: duckdb.DuckDBPyConnection, read_only: bool = False):
        self.conn = conn
        self.read_only = read_only
        if not read_only:
            self.conn.execute(SCHEMA)
            self._retag_if_stale()

    # --- writes -----------------------------------------------------------
    def add_items(self, items: list[dict]) -> int:
        """Insert unseen articles; returns how many new stories arrived.

        A story is new if its headline hasn't been stored before - the
        same Reuters piece surfacing through a second search is stored
        (its link differs) but not counted again.
        """
        if not items:
            return 0
        frame = pd.DataFrame(items).drop_duplicates("id")
        frame["topics"] = [encode_topics(T.tag(t, s))
                           for t, s in zip(frame["title"], frame["summary"])]
        frame["opened_at"] = pd.NaT
        if "dated" not in frame.columns:
            frame["dated"] = True
        frame = frame[ITEM_COLUMNS]
        self.conn.register("_incoming_news", frame)
        new_stories = self.conn.execute(
            "SELECT count(DISTINCT i.title_key) FROM _incoming_news i "
            "WHERE NOT EXISTS (SELECT 1 FROM news_items n WHERE n.title_key = i.title_key)"
        ).fetchone()[0]
        self.conn.execute("INSERT INTO news_items SELECT * FROM _incoming_news "
                          "ON CONFLICT (id) DO NOTHING")
        self.conn.unregister("_incoming_news")
        return int(new_stories)

    def record_feed(self, name: str, attempted: datetime, ok: bool, items: int | None,
                    error: str | None = None, etag: str | None = None,
                    last_modified: str | None = None) -> None:
        previous = self.feed_status().get(name, {})
        self.conn.execute("DELETE FROM news_feeds WHERE feed = ?", [name])
        self.conn.execute(
            "INSERT INTO news_feeds VALUES (?, ?, ?, ?, ?, ?, ?)",
            [name, attempted,
             attempted if ok else previous.get("last_success"),
             items if items is not None else previous.get("items"),
             None if ok else error,
             etag if ok else previous.get("etag"),
             last_modified if ok else previous.get("last_modified")])

    def mark_opened(self, item_id: str, when: datetime | None = None) -> None:
        self.conn.execute("UPDATE news_items SET opened_at = ? WHERE id = ?",
                          [when or _utc_now(), item_id])

    def prune(self, days: int, now: datetime | None = None) -> int:
        cutoff = (now or _utc_now()) - timedelta(days=days)
        before = self.count()
        self.conn.execute("DELETE FROM news_items WHERE published_at < ? AND fetched_at < ?",
                          [cutoff, cutoff])
        return before - self.count()

    def _retag_if_stale(self) -> None:
        row = self.conn.execute(
            "SELECT value FROM news_meta WHERE key = 'tag_version'").fetchone()
        if row and row[0] == str(T.TAG_VERSION):
            return
        items = self.conn.execute("SELECT id, title, summary FROM news_items").df()
        if not items.empty:
            items["topics"] = [encode_topics(T.tag(t, s))
                               for t, s in zip(items["title"], items["summary"])]
            self.conn.register("_retag", items[["id", "topics"]])
            self.conn.execute("UPDATE news_items SET topics = r.topics FROM _retag r "
                              "WHERE news_items.id = r.id")
            self.conn.unregister("_retag")
        self.conn.execute("DELETE FROM news_meta WHERE key = 'tag_version'")
        self.conn.execute("INSERT INTO news_meta VALUES ('tag_version', ?)",
                          [str(T.TAG_VERSION)])

    # --- reads ------------------------------------------------------------
    def count(self) -> int:
        return int(self.conn.execute("SELECT count(*) FROM news_items").fetchone()[0])

    def headlines(self, topic: str | None = None, source: str | None = None,
                  search: str | None = None, limit: int = 500,
                  since: datetime | None = None) -> pd.DataFrame:
        """Newest first, one row per story (the earliest feed to carry it)."""
        where, params = ["1=1"], []
        if topic and topic != T.ALL:
            codes = T.COMMODITY_TOPICS if topic == T.COMMODITIES else (topic,)
            where.append("(" + " OR ".join("topics LIKE ?" for _ in codes) + ")")
            params += [f"%,{c},%" for c in codes]
        if source:
            where.append("source = ?")
            params.append(source)
        if search:
            for word in search.split():
                where.append("(title ILIKE ? OR summary ILIKE ?)")
                params += [f"%{word}%", f"%{word}%"]
        if since is not None:
            where.append("published_at >= ?")
            params.append(since)
        query = f"""
            SELECT * FROM (
                SELECT *, row_number() OVER (PARTITION BY title_key
                          ORDER BY published_at, fetched_at, id) AS _first
                FROM news_items WHERE {' AND '.join(where)}
            ) WHERE _first = 1
            ORDER BY published_at DESC, fetched_at DESC
            LIMIT {int(limit)}"""
        frame = self.conn.execute(query, params).df()
        return frame.drop(columns="_first") if not frame.empty else frame

    def sources(self) -> pd.DataFrame:
        return self.conn.execute(
            "SELECT source, count(*) AS items, max(published_at) AS latest "
            "FROM news_items GROUP BY source ORDER BY source").df()

    def feed_status(self) -> dict[str, dict]:
        frame = self.conn.execute("SELECT * FROM news_feeds").df()
        records = frame.to_dict("records")
        for record in records:
            for key, value in record.items():
                if value is pd.NaT or (isinstance(value, float) and pd.isna(value)):
                    record[key] = None
        return {r["feed"]: r for r in records}

    def last_refresh(self) -> datetime | None:
        value = self.conn.execute("SELECT max(last_attempt) FROM news_feeds").fetchone()[0]
        return None if value is None or pd.isna(value) else pd.Timestamp(value).to_pydatetime()

    # --- plumbing -----------------------------------------------------------
    def thread_copy(self) -> "NewsStore":
        """An independent connection to the same file, for a worker thread."""
        store = NewsStore.__new__(NewsStore)
        store.conn = self.conn.cursor()
        store.read_only = self.read_only
        return store

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass


def open_news_store(path: Path | str | None = None, read_only: bool = False) -> NewsStore:
    path = Path(path or NEWS_DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    if read_only and not path.exists():
        # A read-only connection can't create the schema; make it once.
        open_news_store(path).close()
    try:
        return NewsStore(duckdb.connect(str(path), read_only=read_only), read_only=read_only)
    except duckdb.IOException as exc:
        message = str(exc).lower()
        if "another process" in message or "being used" in message or "lock" in message:
            raise NewsStoreLockedError(str(exc)) from exc
        raise
