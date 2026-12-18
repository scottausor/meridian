"""The feed list, and fetching and reading one feed.

Feeds are declared in `config/news.yaml`: an RSS/Atom `url`, or a
`google` search for publishers with no public feed (Reuters) or that
refuse direct fetches (Argus, Montel, Caixin, ...). Google News keeps
the publisher's name on every item, so those headlines are still filed
under Reuters or Argus, not "Google".

Reading is standard library only - no feedparser - and covers the three
formats in use: RSS 2.0 (most), RSS 1.0 / RDF (Nikkei Asia) and Atom.
Items are found by local tag name, so namespaces don't matter.
"""
from __future__ import annotations

import hashlib
import html
import re
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import requests

from ..core.config import load_yaml

GOOGLE_NEWS = "https://news.google.com/rss/search?hl=en-GB&gl=GB&ceid=GB:en&q="
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
              "COMMODEX/1.0 (personal news reader)")
TIMEOUT = 15
MAX_BYTES = 5_000_000          # a feed is tens of kB; refuse anything absurd
DEFAULT_MINUTES = 5
GOOGLE_MINUTES = 15
MAX_AGE_DAYS = 10


@dataclass(frozen=True)
class Feed:
    name: str
    url: str
    source: str = ""            # "" -> the publisher Google names, per item
    group: str = "wires"
    minutes: int = DEFAULT_MINUTES
    google: bool = False
    enabled: bool = True
    max_age_days: int = MAX_AGE_DAYS


@dataclass
class FeedFetch:
    feed: Feed
    items: list[dict] = field(default_factory=list)
    not_modified: bool = False
    etag: str | None = None
    last_modified: str | None = None
    error: str | None = None


def load_feeds(config: dict | None = None, include_disabled: bool = False) -> list[Feed]:
    config = config if config is not None else load_yaml("news")
    max_age = int(config.get("max_age_days", MAX_AGE_DAYS))
    feeds = []
    for entry in config.get("feeds", []):
        google = entry.get("google")
        url = GOOGLE_NEWS + urllib.parse.quote(google) if google else entry["url"]
        feed = Feed(
            name=entry["name"], url=url,
            source=entry.get("source", entry["name"]) or "",
            group=entry.get("group", "wires"),
            minutes=int(entry.get("minutes", GOOGLE_MINUTES if google else DEFAULT_MINUTES)),
            google=bool(google), enabled=bool(entry.get("enabled", True)),
            max_age_days=int(entry.get("max_age_days", max_age)))
        if feed.enabled or include_disabled:
            feeds.append(feed)
    return feeds


def retention_days(config: dict | None = None) -> int:
    config = config if config is not None else load_yaml("news")
    return int(config.get("retention_days", 120))


# --- reading ------------------------------------------------------------------
_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")
_BAD_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_BARE_AMP = re.compile(r"&(?!#\d+;|#x[0-9a-fA-F]+;|[A-Za-z][A-Za-z0-9]*;)")
_TRACKING = re.compile(r"^(utm_|mc_|cmpid$|ref$|ncid$)")


def clean_text(value: str | None, limit: int | None = None) -> str:
    """Tags out, entities decoded (twice - some feeds double-encode)."""
    if not value:
        return ""
    text = html.unescape(html.unescape(_TAG.sub(" ", value)))
    text = _SPACE.sub(" ", text).strip()
    if limit and len(text) > limit:
        text = text[:limit - 1].rstrip() + "…"
    return text


def title_key(title: str) -> str:
    """What makes two headlines the same story across feeds."""
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def normalise_link(link: str) -> str:
    """Tracking parameters off, so one article is one link."""
    parts = urllib.parse.urlsplit(link.strip())
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
             if not _TRACKING.match(k)]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query),
                                                  fragment=""))


def item_id(link: str) -> str:
    return hashlib.sha1(link.encode("utf-8")).hexdigest()[:20]


def parse_date(text: str | None) -> datetime | None:
    """RFC 822 (RSS) or ISO 8601 (Atom, dc:date) -> naive UTC."""
    if not text:
        return None
    text = text.strip()
    stamp = None
    try:
        stamp = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        try:
            stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if stamp is None:
        return None
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone(timezone.utc).replace(tzinfo=None)
    return stamp


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _parse_xml(content: bytes) -> ET.Element:
    try:
        return ET.fromstring(content)
    except ET.ParseError:
        # The usual breakages: control characters and bare ampersands.
        text = content.decode("utf-8", errors="replace")
        start = min((i for i in (text.find("<rss"), text.find("<feed"),
                                 text.find("<rdf:RDF"), text.find("<?xml")) if i >= 0),
                    default=0)
        text = _BARE_AMP.sub("&amp;", _BAD_XML_CHARS.sub("", text[start:]))
        text = re.sub(r"^<\?xml[^>]*\?>", "", text)
        return ET.fromstring(text)


def parse_feed(content: bytes, feed: Feed, fetched_at: datetime,
               backlog: bool = False) -> list[dict]:
    """Feed XML -> item dicts (id, feed, source, title, link, summary,
    published_at, fetched_at, dated). Items without a title or link are
    skipped.

    An undated item (Nikkei Asia dates none) is filed when it was first
    seen, a second apart in the feed's own newest-first order. On a
    feed's first fetch (`backlog`) that "first seen" is meaningless - the
    whole backlog would land at the top of the screen at once - so those
    are filed a day back instead, and marked undated either way.
    """
    root = _parse_xml(content)
    items = []
    position = 0
    for node in root.iter():
        if _local(node.tag) not in ("item", "entry"):
            continue
        fields: dict[str, str] = {}
        link = None
        publisher = None
        for child in node:
            name = _local(child.tag)
            if name == "link":
                href = child.get("href")
                if href and child.get("rel", "alternate") == "alternate":
                    link = link or href
                elif child.text and child.text.strip():
                    link = link or child.text.strip()
            elif name == "source":
                publisher = (child.text or "").strip() or None
            elif name in ("title", "description", "summary", "content",
                          "pubdate", "published", "updated", "date", "guid"):
                fields.setdefault(name, "".join(child.itertext()))
        if not link and fields.get("guid", "").startswith("http"):
            link = fields["guid"].strip()
        title = clean_text(fields.get("title"))
        if not title or not link:
            continue
        if feed.google and publisher and title.endswith(f" - {publisher}"):
            title = title[: -len(publisher) - 3].rstrip()

        published = (parse_date(fields.get("pubdate")) or parse_date(fields.get("published"))
                     or parse_date(fields.get("date")) or parse_date(fields.get("updated")))
        dated = published is not None
        if not dated:
            published = fetched_at - timedelta(days=1 if backlog else 0, seconds=position)
        elif published > fetched_at:             # dated in the future
            published = fetched_at
        position += 1
        # Old pages a search dredged up are not news.
        if published < fetched_at - timedelta(days=feed.max_age_days):
            continue
        summary = clean_text(fields.get("description") or fields.get("summary")
                             or fields.get("content"), limit=600)
        # Google's "description" is just the headline again, as a link.
        if feed.google or title_key(summary).startswith(title_key(title)):
            summary = ""
        link = normalise_link(link)
        items.append({
            "id": item_id(link), "feed": feed.name,
            # Google items carry the outlet (Reuters, Argus); a direct feed
            # is its own source.
            "source": ((publisher or feed.source or "Google News") if feed.google
                       else (feed.source or feed.name)),
            "title": title, "title_key": title_key(title), "link": link,
            "summary": summary, "published_at": published, "fetched_at": fetched_at,
            "dated": dated,
        })
    return items


def fetch_feed(feed: Feed, etag: str | None = None, last_modified: str | None = None,
               session: requests.Session | None = None,
               now: datetime | None = None, backlog: bool = False) -> FeedFetch:
    """One conditional GET: unchanged feeds cost a 304 and no parsing."""
    result = FeedFetch(feed=feed, etag=etag, last_modified=last_modified)
    now = now or datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    headers = {"User-Agent": USER_AGENT,
               "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml"}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    http = session or requests
    try:
        response = http.get(feed.url, headers=headers, timeout=TIMEOUT, stream=True)
        if response.status_code == 304:
            result.not_modified = True
            return result
        if response.status_code != 200:
            result.error = f"HTTP {response.status_code}"
            return result
        content = response.raw.read(MAX_BYTES + 1, decode_content=True)
        if len(content) > MAX_BYTES:
            result.error = "feed too large"
            return result
        result.items = parse_feed(content, feed, now, backlog=backlog)
        result.etag = response.headers.get("ETag") or None
        result.last_modified = response.headers.get("Last-Modified") or None
    except ET.ParseError as exc:
        result.error = f"not a readable feed ({exc})"
    except requests.RequestException as exc:
        result.error = type(exc).__name__
    return result
