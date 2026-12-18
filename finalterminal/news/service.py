"""Refreshing the feeds, and the headline queries the screens use."""
from __future__ import annotations

import concurrent.futures
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests

from . import topics as T
from .feeds import Feed, fetch_feed, load_feeds, retention_days

# The desktop app refreshes on this cadence; each feed also has its own
# minimum interval (Google News searches 15 min), so a tick only fetches
# the feeds that are due.
REFRESH_MINUTES = 5


@dataclass
class NewsRefreshResult:
    new: int = 0
    fetched: list = field(default_factory=list)       # feed names fetched
    unchanged: list = field(default_factory=list)     # 304 or nothing new
    skipped: list = field(default_factory=list)       # not due yet
    failures: dict = field(default_factory=dict)      # feed -> reason
    per_feed: dict = field(default_factory=dict)      # feed -> new stories
    pruned: int = 0

    def summary(self) -> str:
        tried = len(self.fetched) + len(self.unchanged) + len(self.failures)
        if not tried:
            return "news: nothing due"
        text = f"news: +{self.new} headline{'s' if self.new != 1 else ''} from {tried} feeds"
        if self.failures:
            text += f", {len(self.failures)} failed ({', '.join(sorted(self.failures))})"
        return text


def refresh(store, feeds: list[Feed] | None = None, force: bool = False,
            now: datetime | None = None, fetch=fetch_feed, workers: int = 8,
            prune_days: int | None = None) -> NewsRefreshResult:
    """Fetch every feed that is due and store what's new."""
    feeds = feeds if feeds is not None else load_feeds()
    now = now or datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    status = store.feed_status()
    result = NewsRefreshResult()

    due = []
    for feed in feeds:
        last = (status.get(feed.name) or {}).get("last_attempt")
        if not force and last is not None and now - pd.Timestamp(last) < timedelta(
                minutes=feed.minutes) - timedelta(seconds=30):
            result.skipped.append(feed.name)
        else:
            due.append(feed)

    session = requests.Session()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {
            pool.submit(fetch, feed, (status.get(feed.name) or {}).get("etag"),
                        (status.get(feed.name) or {}).get("last_modified"),
                        session=session, now=now,
                        backlog=feed.name not in status): feed
            for feed in due}
        fetches = []
        for future in concurrent.futures.as_completed(futures):
            feed = futures[future]
            try:
                fetches.append(future.result())
            except Exception as exc:              # a bug in one feed's parse
                from .feeds import FeedFetch
                fetches.append(FeedFetch(feed=feed, error=f"{type(exc).__name__}: {exc}"))

    # Writes stay on this thread - one connection, in feed order.
    for fetched in sorted(fetches, key=lambda f: f.feed.name):
        name = fetched.feed.name
        if fetched.error:
            result.failures[name] = fetched.error
            store.record_feed(name, now, ok=False, items=None, error=fetched.error)
            continue
        if fetched.not_modified:
            result.unchanged.append(name)
            store.record_feed(name, now, ok=True, items=None,
                              etag=fetched.etag, last_modified=fetched.last_modified)
            continue
        new = store.add_items(fetched.items)
        result.new += new
        result.per_feed[name] = new
        result.fetched.append(name)
        store.record_feed(name, now, ok=True, items=len(fetched.items),
                          etag=fetched.etag, last_modified=fetched.last_modified)

    days = prune_days if prune_days is not None else retention_days()
    result.pruned = store.prune(days, now=now)
    return result


def resolve_filter(legs: list[str] | None, args: list[str] | None):
    """What a NEWS command asks for: (topic, search text, title).

    `NEWS` -> everything; `API4 NEWS` -> the instrument's topic (coal);
    `NEWS COAL`, `NEWS LNG` -> a topic; `NEWS GAS STORAGE` -> the Gas
    topic, searched for "storage"; anything else is a search:
    `NEWS RICHARDS BAY`.
    """
    from ..core.symbols import resolve

    topic, words = None, list(args or [])
    if words:
        topic = T.resolve_topic(words[0])
        if topic is None and len(words) == 1:
            instrument = resolve(words[0])
            topic = T.instrument_topic(instrument.key) if instrument else None
        if topic is not None:
            words = words[1:]
    if topic is None and legs:
        topic = T.instrument_topic(legs[0])
    search = " ".join(words).strip() or None
    return (topic or T.ALL), search


def since_label(stamp) -> str:
    """How long ago, compactly: 4m, 3h, 2d."""
    if stamp is None or pd.isna(stamp):
        return "--"
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    minutes = max(0, int((now - pd.Timestamp(stamp).to_pydatetime()).total_seconds() // 60))
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 48 * 60:
        return f"{minutes // 60}h"
    return f"{minutes // 1440}d"
