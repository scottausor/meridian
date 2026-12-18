"""`python -m finalterminal news` - headlines in the terminal.

    python -m finalterminal news                  refresh what's due, latest 40
    python -m finalterminal news coal             a topic, as NEWS COAL
    python -m finalterminal news api4             an instrument's topic (coal)
    python -m finalterminal news richards bay     anything else is a search
    python -m finalterminal news --source Reuters --limit 100 --links
    python -m finalterminal news --feeds          which feeds work, which fail
"""
from __future__ import annotations

from rich.console import Console
from rich.table import Table
from rich.text import Text

from . import topics as T
from .feeds import load_feeds
from .service import refresh, resolve_filter, since_label
from .store import NewsStoreLockedError, open_news_store

ACCENT, MUTED, NEGATIVE, POSITIVE, CYAN = "#ff9f1c", "#8a8f98", "#ff5c5c", "#3ddc84", "#4dd0e1"


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "news", help="headlines: wires, commodity press and coal searches")
    parser.add_argument("words", nargs="*",
                        help="a topic (coal, oil, gas, macro, ...), an instrument "
                             "(api4, brn) or search words")
    parser.add_argument("--limit", type=int, default=40)
    parser.add_argument("--source", help="only this publisher, e.g. Reuters")
    parser.add_argument("--links", action="store_true", help="print each article's link")
    parser.add_argument("--no-refresh", action="store_true",
                        help="show what is stored without fetching")
    parser.add_argument("--force", action="store_true",
                        help="fetch every feed, due or not")
    parser.add_argument("--feeds", action="store_true", help="feed health table")


def render_headlines(frame, title: str = "", links: bool = False, width: int = 150) -> Table:
    table = Table(title=title or None, title_style=f"bold {ACCENT}",
                  header_style=f"bold {ACCENT}", border_style="#2a2e35",
                  expand=False, pad_edge=False)
    table.add_column("Age", justify="right", style=MUTED, no_wrap=True)
    table.add_column("Source", style=CYAN, no_wrap=True, max_width=22)
    table.add_column("Headline", overflow="fold", max_width=max(40, width - 60))
    table.add_column("Topics", style=MUTED, max_width=26)
    for row in frame.itertuples():
        headline = Text(row.title, style=MUTED if row.opened_at is not None
                        and str(row.opened_at) != "NaT" else "")
        if links:
            headline.append(f"\n{row.link}", style=MUTED)
        topics = " ".join(T.label(c) for c in row.topics.strip(",").split(",") if c)
        age = since_label(row.published_at)
        table.add_row(age if row.dated else "~" + age, row.source, headline, topics)
    return table


def _feeds_table(store) -> Table:
    status = store.feed_status()
    table = Table(header_style=f"bold {ACCENT}", border_style="#2a2e35", pad_edge=False)
    for name, justify in (("Feed", "left"), ("Group", "left"), ("Every", "right"),
                          ("Last try", "right"), ("Last ok", "right"),
                          ("Items", "right"), ("Status", "left")):
        table.add_column(name, justify=justify)
    for feed in load_feeds(include_disabled=True):
        s = status.get(feed.name, {})
        state = (Text("disabled", style=MUTED) if not feed.enabled
                 else Text(s["error"], style=NEGATIVE) if s.get("error")
                 else Text("ok", style=POSITIVE) if s.get("last_success")
                 else Text("not fetched yet", style=MUTED))
        table.add_row(feed.name + (" (Google News)" if feed.google else ""), feed.group,
                      f"{feed.minutes}m", since_label(s.get("last_attempt")),
                      since_label(s.get("last_success")),
                      str(s.get("items") if s.get("items") is not None else "--"), state)
    return table


def main(args) -> int:
    console = Console()
    try:
        store = open_news_store()
    except NewsStoreLockedError:
        console.print(f"[{NEGATIVE}]The news store is open in the COMMODEX window.[/]\n"
                      "DuckDB allows one writer: use the NEWS screen there (F12), or "
                      "close the window and re-run this.")
        return 1
    try:
        if not args.no_refresh:
            result = refresh(store, force=args.force)
            style = NEGATIVE if result.failures else MUTED
            console.print(f"[{style}]{result.summary()}[/]")
        if args.feeds:
            console.print(_feeds_table(store))
            return 0
        topic, search = resolve_filter([], [w.upper() for w in args.words])
        if search:
            search = " ".join(args.words[-len(search.split()):])   # original case
        frame = store.headlines(topic=topic, source=args.source, search=search,
                                limit=args.limit)
        title = f"NEWS  {T.label(topic)}" + (f"  '{search}'" if search else "") \
            + (f"  {args.source}" if args.source else "")
        if frame.empty:
            console.print(f"[{MUTED}]{title}: no headlines match.[/]")
            return 0
        console.print(render_headlines(frame, title, links=args.links, width=console.width))
        console.print(f"[{MUTED}]~ = the feed gives no time; age since COMMODEX first saw "
                      f"it.  --links prints each article's address.[/]")
        return 0
    finally:
        store.close()
