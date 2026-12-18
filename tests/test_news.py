"""News: reading feeds, topics, the store, refreshing, the NEWS screen.

No network: feeds are inline XML samples in the shapes the real ones
use (RSS 2.0, Nikkei's undated RSS 1.0, Atom, Google News), and fetching
goes through fakes. The screen is built offscreen on in-memory stores.

    python tests/test_news.py
"""
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import duckdb

from finalterminal.core.command import INSTRUMENT_FREE, parse
from finalterminal.news import feeds as F
from finalterminal.news import topics as T
from finalterminal.news.service import refresh, resolve_filter
from finalterminal.news.store import NewsStore, encode_topics

PASS, FAIL = [], []


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}"
          + (f"   {detail}" if detail else ""))


NOW = datetime(2026, 9, 29, 20, 0, 0)
WIRE = F.Feed(name="FT Commodities", url="https://example.test/ft", source="Financial Times")
GOOGLE = F.Feed(name="Reuters Commodities & Energy", url="https://news.google.com/x",
                source="Reuters", google=True)
SEARCH = F.Feed(name="Search: thermal coal", url="https://news.google.com/y",
                source="", google=True)
NIKKEI = F.Feed(name="Nikkei Asia", url="https://example.test/nikkei")

RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>FT</title>
<item><title>Coal prices climb as Richards Bay exports slow</title>
  <link>https://www.ft.com/content/abc?utm_source=rss&amp;id=7</link>
  <description><![CDATA[<p>South African shipments fell &amp;#8217;sharply&amp;#8217; in September.</p>]]></description>
  <pubDate>Tue, 29 Sep 2026 17:25:41 GMT</pubDate></item>
<item><title>Fed holds rates; traders fed up with guidance</title>
  <link>https://www.ft.com/content/def</link>
  <pubDate>Tue, 29 Sep 2026 18:00:00 +0200</pubDate></item>
<item><title>Tomorrow's story</title><link>https://www.ft.com/content/future</link>
  <pubDate>Wed, 30 Sep 2026 09:00:00 GMT</pubDate></item>
<item><title>An old page a search dredged up</title><link>https://www.ft.com/content/old</link>
  <pubDate>Sat, 12 May 2018 18:08:15 GMT</pubDate></item>
<item><title></title><link>https://www.ft.com/content/untitled</link></item>
<item><title>No link at all</title></item>
</channel></rss>"""

GOOGLE_RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Oil falls as OPEC+ weighs output rise - Reuters</title>
  <link>https://news.google.com/rss/articles/CBMiAAA?oc=5</link>
  <description>&lt;a href="x"&gt;Oil falls as OPEC+ weighs output rise&lt;/a&gt;</description>
  <pubDate>Tue, 29 Sep 2026 19:03:45 GMT</pubDate>
  <source url="https://www.reuters.com">Reuters</source></item>
</channel></rss>"""

SEARCH_RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Indonesia tightens coal export rules - Indonesia Business Post</title>
  <link>https://news.google.com/rss/articles/CBMiBBB</link>
  <pubDate>Tue, 29 Sep 2026 11:18:10 GMT</pubDate>
  <source url="https://indonesiabusinesspost.com">Indonesia Business Post</source></item>
</channel></rss>"""

RDF = b"""<?xml version="1.0" encoding="UTF-8"?>
<rdf:RDF xmlns="http://purl.org/rss/1.0/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<channel rdf:about="https://asia.nikkei.com/rss"><title>Nikkei Asia</title>
  <items><rdf:Seq><rdf:li resource="https://asia.nikkei.com/a"/></rdf:Seq></items></channel>
<item rdf:about="https://asia.nikkei.com/a"><title>Philippine nickel exports soar</title>
  <link>https://asia.nikkei.com/a</link></item>
<item rdf:about="https://asia.nikkei.com/b"><title>China's malls expand</title>
  <link>https://asia.nikkei.com/b</link></item>
</rdf:RDF>"""

ATOM = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Mining</title>
<entry><title>BHP lifts iron ore guidance</title>
  <link rel="alternate" href="https://mining.example/bhp"/>
  <link rel="enclosure" href="https://mining.example/bhp.jpg"/>
  <updated>2026-09-29T12:54:34Z</updated><summary>Pilbara output up 4%.</summary></entry>
</feed>"""

BROKEN = b"""<?xml version="1.0"?><rss><channel>
<item><title>Glencore & Anglo in talks\x0b</title><link>https://x.example/g</link>
<pubDate>Tue, 29 Sep 2026 10:00:00 GMT</pubDate></item></channel></rss>"""


print("\n=== reading feeds ===")
items = F.parse_feed(RSS, WIRE, NOW)
titles = [i["title"] for i in items]
check("RSS 2.0 items read; untitled and link-less skipped",
      titles[:2] == ["Coal prices climb as Richards Bay exports slow",
                     "Fed holds rates; traders fed up with guidance"], str(titles))
check("a 2018 page is not news (older than max_age_days)",
      "An old page a search dredged up" not in titles)
coal = items[0]
check("summary: tags out, double-encoded entities decoded",
      coal["summary"] == "South African shipments fell ’sharply’ in September.",
      repr(coal["summary"]))
check("tracking parameters stripped from the link",
      coal["link"] == "https://www.ft.com/content/abc?id=7", coal["link"])
check("published as naive UTC",
      coal["published_at"] == datetime(2026, 9, 29, 17, 25, 41)
      and items[1]["published_at"] == datetime(2026, 9, 29, 16, 0, 0))
future = next(i for i in items if i["title"] == "Tomorrow's story")
check("a future date is clamped to when it was fetched", future["published_at"] == NOW)
check("the feed's own source name", coal["source"] == "Financial Times")

g = F.parse_feed(GOOGLE_RSS, GOOGLE, NOW)[0]
check("Google News: ' - Reuters' comes off the headline",
      g["title"] == "Oil falls as OPEC+ weighs output rise", g["title"])
check("Google News: filed under the publisher", g["source"] == "Reuters")
check("Google's description (the headline again) is dropped", g["summary"] == "")
s = F.parse_feed(SEARCH_RSS, SEARCH, NOW)[0]
check("a search feed names each item's publisher",
      s["source"] == "Indonesia Business Post" and s["title"] == "Indonesia tightens coal export rules")

nikkei = F.parse_feed(RDF, NIKKEI, NOW)
check("RSS 1.0 / RDF (Nikkei) read", [i["title"] for i in nikkei]
      == ["Philippine nickel exports soar", "China's malls expand"])
check("undated items: marked, filed when seen, in the feed's order",
      not nikkei[0]["dated"] and nikkei[0]["published_at"] == NOW
      and nikkei[1]["published_at"] == NOW - timedelta(seconds=1))
backlog = F.parse_feed(RDF, NIKKEI, NOW, backlog=True)
check("a first fetch's undated backlog is filed a day back, not on top",
      backlog[0]["published_at"] == NOW - timedelta(days=1))

atom = F.parse_feed(ATOM, WIRE, NOW)[0]
check("Atom: the alternate link, not the enclosure",
      atom["link"] == "https://mining.example/bhp" and atom["summary"] == "Pilbara output up 4%.")
check("Atom date", atom["published_at"] == datetime(2026, 9, 29, 12, 54, 34))
broken = F.parse_feed(BROKEN, WIRE, NOW)
check("bare & and control characters are repaired, not fatal",
      [i["title"] for i in broken] == ["Glencore & Anglo in talks"], str(broken))

loaded = F.load_feeds()
check("the configured feeds load", len(loaded) >= 40, str(len(loaded)))
check("Google searches every 15 minutes, direct feeds every 5",
      all(f.minutes == 15 for f in loaded if f.google)
      and any(f.minutes == 5 for f in loaded if not f.google))
check("the asked-for publishers are all there",
      {"Bloomberg", "Reuters", "Financial Times", "MINING.COM", "SCMP"}
      <= {f.source for f in loaded})
check("WSJ comes through Google (its own feeds froze in Jan 2025)",
      all(f.google for f in loaded if f.source == "WSJ"))


class Response:
    def __init__(self, status, body=b"", headers=None):
        self.status_code, self.headers = status, headers or {}
        self.raw = type("Raw", (), {"read": lambda _s, n, decode_content=True: body[:n]})()


class Session:
    def __init__(self, response):
        self.response, self.sent = response, None

    def get(self, url, headers=None, timeout=None, stream=False):
        self.sent = headers
        return self.response


session = Session(Response(200, RSS, {"ETag": '"v2"', "Last-Modified": "Tue, 29 Sep 2026 19:00:00 GMT"}))
fetched = F.fetch_feed(WIRE, etag='"v1"', session=session, now=NOW)
check("a conditional GET: the stored ETag is sent",
      session.sent.get("If-None-Match") == '"v1"')
check("200: items and the new ETag", len(fetched.items) == 3 and fetched.etag == '"v2"',
      f"{len(fetched.items)} {fetched.etag}")
check("304: unchanged, nothing parsed",
      F.fetch_feed(WIRE, session=Session(Response(304)), now=NOW).not_modified)
check("an HTTP error is reported, not raised",
      F.fetch_feed(WIRE, session=Session(Response(403)), now=NOW).error == "HTTP 403")
huge = F.fetch_feed(WIRE, session=Session(Response(200, b"x" * (F.MAX_BYTES + 10))), now=NOW)
check("an absurdly large response is refused", huge.error == "feed too large")


print("\n=== topics ===")
check("Richards Bay and coal -> Coal", T.tag("Coal prices climb as Richards Bay exports slow") == ["COAL"])
check("API2 in capitals -> Coal", "COAL" in T.tag("API2 swaps slide"))
check("the Fed is Macro; 'fed up' is not",
      "MACRO" in T.tag("Fed holds rates") and "MACRO" not in T.tag("Workers fed up with pay"))
check("Goldman is not gold", "PRECIOUS" not in T.tag("Goldman raises forecast"))
check("OPEC+ -> Oil", "OIL" in T.tag("OPEC+ weighs output rise"))
check("LNG -> Gas", T.tag("Shell backs LNG Canada expansion") == ["GAS"])
check("Capesize and freight -> Shipping", "SHIPPING" in T.tag("Capesize freight rates jump"))
check("a summary counts too", "COAL" in T.tag("Baltic Dry Index falls", "coal cargoes eased"))
check("instrument topics", [T.instrument_topic(k) for k in ("API4", "BRN", "JKM", "TIO", "GOLD", "CORN")]
      == ["COAL", "OIL", "GAS", "METALS", "PRECIOUS", "AGS"])
check("typed topics", [T.resolve_topic(w) for w in ("coal", "LNG", "geo", "commodities", "nope")]
      == ["COAL", "GAS", "GEO", "COMMODITIES", None])


print("\n=== what a NEWS command asks for ===")
cases = {
    ((), ()): ("ALL", None),
    (("API4",), ()): ("COAL", None),
    ((), ("COAL",)): ("COAL", None),
    ((), ("LNG",)): ("GAS", None),
    ((), ("GAS", "STORAGE")): ("GAS", "STORAGE"),
    ((), ("RICHARDS", "BAY")): ("ALL", "RICHARDS BAY"),
    (("BRN",), ("OPEC",)): ("OIL", "OPEC"),
    ((), ("COPPER",)): ("METALS", None),
}
for (legs, args), expected in cases.items():
    got = resolve_filter(list(legs), list(args))
    check(f"legs={list(legs)} args={list(args)} -> {expected}", got == expected, str(got))
check("NEWS is not tied to the loaded instrument",
      parse("NEWS", current="API4").legs == [] and "NEWS" in INSTRUMENT_FREE)
check("API4 NEWS keeps the instrument", parse("API4 NEWS", current="BRN").legs == ["API4"])
check("N, TOP and HEADLINES are NEWS",
      {parse(a).function for a in ("N", "TOP", "HEADLINES")} == {"NEWS"})
check("other functions still take the loaded instrument",
      parse("SEAS", current="API4").legs == ["API4"])


print("\n=== the store ===")
store = NewsStore(duckdb.connect(":memory:"))
first = store.add_items(F.parse_feed(RSS, WIRE, NOW))
check("new stories counted", first == 3, str(first))
again = store.add_items(F.parse_feed(RSS, WIRE, NOW))
check("the same items again: nothing new", again == 0)
copy = dict(F.parse_feed(RSS, WIRE, NOW)[0], id="other-link", feed="Search: thermal coal",
            source="Mining Weekly", published_at=NOW)
check("the same headline from another feed is stored but not new",
      store.add_items([copy]) == 0 and store.count() == 4)
all_rows = store.headlines()
check("one row per story, the earliest feed's", len(all_rows) == 3
      and all_rows.loc[all_rows["title"].str.startswith("Coal"), "source"].item() == "Financial Times")
check("newest first", list(all_rows["published_at"]) == sorted(all_rows["published_at"], reverse=True))
store.add_items(F.parse_feed(GOOGLE_RSS, GOOGLE, NOW) + F.parse_feed(ATOM, WIRE, NOW))
check("topic filter", list(store.headlines(topic="COAL")["title"])
      == ["Coal prices climb as Richards Bay exports slow"])
check("COMMODITIES = any market topic, not macro-only news",
      set(store.headlines(topic=T.COMMODITIES)["title"])
      == {"Coal prices climb as Richards Bay exports slow",
          "Oil falls as OPEC+ weighs output rise", "BHP lifts iron ore guidance"})
check("source filter", list(store.headlines(source="Reuters")["title"])
      == ["Oil falls as OPEC+ weighs output rise"])
check("search: every word, title or summary",
      list(store.headlines(search="south african")["title"])
      == ["Coal prices climb as Richards Bay exports slow"])
rid = store.headlines(source="Reuters")["id"].item()
store.mark_opened(rid, NOW)
check("opened is remembered", store.headlines(source="Reuters")["opened_at"].notna().item())

store.record_feed("FT Commodities", NOW, ok=True, items=6, etag='"v2"')
store.record_feed("FT Commodities", NOW + timedelta(minutes=5), ok=False, items=None,
                  error="HTTP 500")
status = store.feed_status()["FT Commodities"]
check("a failure keeps the last success and ETag",
      status["error"] == "HTTP 500" and status["etag"] == '"v2"'
      and status["last_success"] == NOW and status["items"] == 6, str(status))
store.conn.execute("UPDATE news_items SET published_at = ?, fetched_at = ? WHERE id = ?",
                   [NOW - timedelta(days=200), NOW - timedelta(days=200), rid])
check("prune drops what is past retention", store.prune(120, now=NOW) == 1)
store.conn.execute("UPDATE news_items SET topics = ','")
store.conn.execute("UPDATE news_meta SET value = '0'")
store._retag_if_stale()
check("a tag-rule change re-tags what is stored",
      len(store.headlines(topic="COAL")) == 1)
check("topics encode with edge commas", encode_topics(["COAL", "OIL"]) == ",COAL,OIL,")


print("\n=== refreshing ===")
calls = []


def fake_fetch(feed, etag=None, last_modified=None, session=None, now=None, backlog=False):
    calls.append((feed.name, etag, backlog))
    if feed.name == "Broken":
        return F.FeedFetch(feed=feed, error="HTTP 500")
    if feed.name == "Quiet":
        return F.FeedFetch(feed=feed, not_modified=True, etag=etag)
    body = RDF if feed is NIKKEI else RSS
    return F.FeedFetch(feed=feed, items=F.parse_feed(body, feed, now, backlog=backlog),
                       etag='"e1"')


quiet = F.Feed(name="Quiet", url="u")
broken_feed = F.Feed(name="Broken", url="u")
fresh = NewsStore(duckdb.connect(":memory:"))
result = refresh(fresh, [WIRE, NIKKEI, quiet, broken_feed], now=NOW, fetch=fake_fetch,
                 prune_days=120)
check("every feed fetched on the first run", len(calls) == 4)
check("first fetch is a backlog", all(b for _, _, b in calls))
check("new stories counted across feeds", result.new == 5, result.summary())
check("a failing feed is reported, the rest stored",
      result.failures == {"Broken": "HTTP 500"} and "Broken" in fresh.feed_status())
check("summary reads", result.summary() == "news: +5 headlines from 4 feeds, 1 failed (Broken)",
      result.summary())
calls.clear()
soon = refresh(fresh, [WIRE, NIKKEI, quiet, broken_feed], now=NOW + timedelta(minutes=2),
               fetch=fake_fetch, prune_days=120)
check("nothing is due two minutes later", not calls and len(soon.skipped) == 4)
calls.clear()
later = refresh(fresh, [WIRE, NIKKEI, quiet, broken_feed], now=NOW + timedelta(minutes=6),
                fetch=fake_fetch, prune_days=120)
check("due again after its interval, with its ETag, no longer a backlog",
      ("FT Commodities", '"e1"', False) in calls, str(calls))
check("304 counted as unchanged", "Quiet" in later.unchanged)
calls.clear()
refresh(fresh, [WIRE], now=NOW + timedelta(minutes=7), fetch=fake_fetch, force=True,
        prune_days=120)
check("force fetches whatever is due or not", len(calls) == 1)


print("\n=== isolation ===")
probe = subprocess.run(
    [sys.executable, "-c",
     "import sys; import finalterminal.news, finalterminal.news.cli; "
     "bad=[m for m in sys.modules if m.startswith(('finalterminal.data', 'finalterminal.analytics', "
     "'finalterminal.desktop', 'finalterminal.equities'))]; print(bad)"],
    capture_output=True, text=True, cwd=str(ROOT))
check("the news package pulls in no price data, analytics, UI or equities module",
      probe.stdout.strip() == "[]", probe.stdout.strip() or probe.stderr[-300:])


print("\n=== the NEWS screen ===")
from PySide6 import QtWidgets  # noqa: E402

from finalterminal.desktop.news_panel import NewsPanel, time_label  # noqa: E402

app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
panel = NewsPanel(fresh)
opened = []
panel.open_url = opened.append
label = panel.update_view(None, "API4", [], [])
check("NEWS shows everything", panel.topic == "ALL" and panel.model.rowCount() == 5, label)
label = panel.update_view(None, "API4", ["API4"], [])
check("API4 NEWS narrows to coal",
      panel.topic == "COAL" and panel.model.rowCount() == 1
      and panel._buttons["COAL"].isChecked(), label)
check("the label says so", label == "NEWS  Coal  1 headlines", label)
panel.set_topic("ALL")
panel.search_box.setText("nickel")
panel._on_search()
check("search box filters", panel.model.rowCount() == 1)
panel.search_box.setText("")
panel._on_search()
check("undated headlines carry a ~", any(t.startswith("~") for t in panel._frame["time"]))
panel.open_row(0)
check("opening a row goes to the browser, with the article's link",
      opened == [panel._frame.iloc[0]["link"]])
check("and it dims", bool(panel._frame.iloc[0]["opened"]))
check("the source list has every publisher, busiest first",
      panel.source_combo.count() == 1 + len(fresh.sources())
      and panel.source_combo.itemData(0) is None)
panel.source_combo.setCurrentIndex(panel.source_combo.findData("Nikkei Asia"))
check("picking a source filters", panel.model.rowCount() == 2)
check("GAS & LNG shows its ampersand", panel._buttons["GAS"].text() == "GAS && LNG")
unavailable = NewsPanel(None, "news database is open in another process")
check("no store: says why instead of failing",
      unavailable.update_view(None, "API4", [], []) == "NEWS  unavailable"
      and "another process" in unavailable.note.text())
check("today's times are just HH:MM",
      len(time_label(datetime.utcnow())) == 5)

print("\n" + "=" * 60)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
for name in FAIL:
    print("  FAILED:", name)
sys.exit(1 if FAIL else 0)
