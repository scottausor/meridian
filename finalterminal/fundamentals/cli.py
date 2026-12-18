"""`python -m finalterminal fund` - fundamentals from the command line.

    python -m finalterminal fund                        the Rhine and storage tables (FUND)
    python -m finalterminal fund import FILE.xlsx       an AGSI+ storage export (as EU), or a
                                                   PEGELONLINE gauge export (named by file)
    python -m finalterminal fund import FILE.xlsx --region DE
    python -m finalterminal fund import "historical data/pegel/KAUB.csv"   rebuild Kaub
    python -m finalterminal fund key                    store the AGSI+ API key (prompted)
    python -m finalterminal fund sync                   pull what is due: gauges, storage, and
                                                   any changed workbook in supply-demand/
    python -m finalterminal fund sync --full            storage: every region back to 2011
    python -m finalterminal fund status                 what is stored, when it last synced

The desktop window holds data/fundamentals.duckdb while it is open, so
import and sync from here need it closed - or use FUND there (F8,
Ctrl+R syncs).
"""
from __future__ import annotations

import getpass

from rich.console import Console
from rich.table import Table
from rich.text import Text

from . import gie
from .service import (
    CombinedSync,
    GaugeMismatchError,
    RegionMismatchError,
    import_file,
    levels_overview,
    not_reporting_note,
    storage_overview,
    sync_levels,
    sync_storage,
)
from .store import FundamentalsStoreLockedError, open_fundamentals_store

ACCENT, MUTED, NEGATIVE, POSITIVE = "#ff9f1c", "#8a8f98", "#ff5c5c", "#3ddc84"


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "fund", help="fundamentals: Rhine water level (PEGELONLINE), gas storage (AGSI+)")
    parser.add_argument("what", nargs="?", default="show",
                        choices=("show", "import", "key", "sync", "status"))
    parser.add_argument("file", nargs="?", help="the workbook, for `import`")
    parser.add_argument("--region", action="append",
                        help="EU, DE, IT ... (import: the workbook's region, default EU; "
                             "sync: repeat to limit)")
    parser.add_argument("--full", action="store_true", help="sync: from 2011, every region")
    parser.add_argument("--force", action="store_true",
                        help="import: skip the region check; sync: ask even if not due")


def _signed(value, fmt="{:+,.2f}") -> Text:
    if value is None or value != value:
        return Text("--", style=MUTED)
    return Text(fmt.format(value), style=POSITIVE if value > 0 else NEGATIVE if value < 0 else MUTED)


def overview_table(store) -> Table | None:
    frame = storage_overview(store)
    if frame.empty:
        return None
    latest = frame["date"].max()
    note = not_reporting_note(frame)
    table = Table(title=f"EUROPEAN GAS STORAGE   GIE AGSI+   gas day {latest:%d %b %Y}",
                  title_style=f"bold {ACCENT}", header_style=f"bold {ACCENT}",
                  border_style="#2a2e35", pad_edge=False,
                  caption=note or None, caption_style=MUTED)
    for name in ("Ticker", "Region", "Gas day", "% full", "1d pp", "7d pp", "Last yr",
                 "vs LY pp", "5y avg", "vs 5y pp", "TWh", "Cap TWh", "Net 7d GWh/d", "St"):
        table.add_column(name, justify="left" if name in ("Ticker", "Region", "St") else "right")

    def num(value, fmt="{:,.2f}"):
        return "--" if value is None or value != value else fmt.format(value)

    for row in frame.itertuples():
        table.add_row(Text(row.key, style=ACCENT), row.region, f"{row.date:%d %b}",
                      num(row.full), _signed(row.chg_1d), _signed(row.chg_7d), num(row.y1),
                      _signed(row.vs_y1), num(row.avg5), _signed(row.vs_avg5),
                      num(row.twh, "{:,.1f}"), num(row.capacity, "{:,.1f}"),
                      _signed(row.net_7d, "{:+,.0f}"), row.status)
    return table


def levels_table(store) -> Table | None:
    frame = levels_overview(store)
    if frame.empty:
        return None
    table = Table(title="RHINE WATER LEVEL   WSV PEGELONLINE", title_style=f"bold {ACCENT}",
                  header_style=f"bold {ACCENT}", border_style="#2a2e35", pad_edge=False)
    for name in ("Ticker", "Gauge", "Reading at", "Level cm", "Day mean", "1d cm", "7d cm",
                 "Last yr", "vs LY cm", "5y avg", "vs 5y cm", "vs GlW cm", "Depth ~m", ""):
        table.add_column(name, justify="left" if name in ("Ticker", "Gauge", "") else "right")

    def num(value, fmt="{:,.1f}"):
        return "--" if value is None or value != value else fmt.format(value)

    for row in frame.itertuples():
        stamp = f"{row.reading_at:%d %b %H:%M}" if row.reading_at == row.reading_at else "--"
        table.add_row(Text(row.key, style=ACCENT), row.region, stamp, num(row.latest, "{:,.0f}"),
                      num(row.mean), _signed(row.chg_1d, "{:+,.1f}"), _signed(row.chg_7d, "{:+,.1f}"),
                      num(row.y1), _signed(row.vs_y1, "{:+,.1f}"), num(row.avg5),
                      _signed(row.vs_avg5, "{:+,.1f}"), _signed(row.vs_glw, "{:+,.0f}"),
                      num(row.depth / 100 if row.depth == row.depth and row.depth is not None
                          else None, "{:,.2f}"),
                      Text("BELOW RECORD LOW", style=NEGATIVE) if row.below_record else "")
    return table


def _status_table(store) -> Table:
    coverage = store.coverage()
    table = Table(header_style=f"bold {ACCENT}", border_style="#2a2e35", pad_edge=False)
    for name in ("Dataset", "Region", "From", "To", "Days", "Sources", "API last ok", "Error"):
        table.add_column(name)
    keys = set()
    for dataset in ("wsv_level", gie.DATASET):
        keys |= {(dataset, r) for r in store.sync_status(dataset)}
    if not coverage.empty:
        keys |= set(zip(coverage["dataset"], coverage["region"]))
    for dataset, region in sorted(keys):
        row = coverage[(coverage["dataset"] == dataset) & (coverage["region"] == region)] \
            if not coverage.empty else coverage
        s = store.sync_status(dataset).get(region, {})
        table.add_row(dataset, region,
                      f"{row['first_date'].iloc[0]:%Y-%m-%d}" if not row.empty else "--",
                      f"{row['last_date'].iloc[0]:%Y-%m-%d}" if not row.empty else "--",
                      f"{int(row['days'].iloc[0]):,}" if not row.empty else "0",
                      row["sources"].iloc[0] if not row.empty else "--",
                      f"{s['last_success']:%Y-%m-%d %H:%M}" if s.get("last_success") else "--",
                      Text(s.get("error") or "", style=NEGATIVE))
    return table


def main(args) -> int:
    console = Console()
    if args.what == "key":
        key = getpass.getpass("AGSI+ API key (input hidden): ").strip()
        if not key:
            console.print(f"[{NEGATIVE}]No key entered - nothing saved.[/]")
            return 1
        path = gie.save_api_key(key)
        console.print(f"Saved to {path}.  `python -m finalterminal fund sync --full` pulls every "
                      "region; the desktop app then keeps it current.")
        return 0

    try:
        store = open_fundamentals_store(read_only=args.what in ("show", "status"))
    except FundamentalsStoreLockedError:
        console.print(f"[{NEGATIVE}]The fundamentals store is open in the COMMODEX window.[/]\n"
                      "DuckDB allows one writer: use FUND there (F8; Ctrl+R updates), or "
                      "close the window and re-run this.")
        return 1
    try:
        if args.what == "import":
            if not args.file:
                console.print(f"[{NEGATIVE}]fund import needs the workbook's path[/]")
                return 2
            region = (args.region or [None])[0]
            try:
                result = import_file(store, args.file, region, check=not args.force)
            except RegionMismatchError as exc:
                console.print(f"[{NEGATIVE}]{exc}[/]  (--force loads it anyway)")
                return 1
            except GaugeMismatchError as exc:
                console.print(f"[{NEGATIVE}]{exc}[/]")
                return 1
            console.print(result.summary())
        elif args.what == "sync":
            from .pegel import gauges
            gauge_codes = {g.region for g in gauges()}
            asked = [r.upper() for r in args.region or []]
            forced = args.force or bool(asked)
            parts = []
            if not asked or set(asked) & gauge_codes:
                parts.append(sync_levels(store, regions=[r for r in asked if r in gauge_codes]
                                         or None, force=forced))
            if not asked or set(asked) - gauge_codes:
                parts.append(sync_storage(store, regions=[r for r in asked
                                                          if r not in gauge_codes] or None,
                                          full=args.full, force=forced))
            if not asked:
                # Supply & demand: the workbooks in supply-demand/ that changed
                # since they were last read (all of them with --force).
                from . import trade
                parts.append(trade.scan(store, force=args.force))
            result = CombinedSync(parts)
            console.print(f"[{NEGATIVE if not result.ok else MUTED}]{result.summary()}[/]")
            for region, error in result.failures.items():
                console.print(f"  [{NEGATIVE}]{region}: {error}[/]")
        elif args.what == "status":
            console.print(_status_table(store))
            from . import trade
            loaded = trade.datasets_loaded(store)
            for row in loaded.itertuples():
                console.print(f"S&D {row.dataset:8} {row.rows:>9,} values, data to "
                              f"{row.last_period:%b %Y}, imported {row.imported_at:%Y-%m-%d %H:%M}"
                              f"  [{MUTED}]{row.path}[/]")
            console.print(f"[{MUTED}]API key: "
                          f"{'set' if gie.load_api_key() else 'not set (python -m finalterminal fund key)'}[/]")
            return 0
        shown = False
        for table in (levels_table(store), overview_table(store)):
            if table is not None:
                console.print(table)
                shown = True
        if not shown:
            console.print(f"[{MUTED}]No fundamentals yet: `fund sync` (the Rhine needs no key), "
                          "`fund import <file>`, or `fund key` for gas storage.[/]")
        return 0
    finally:
        store.close()
