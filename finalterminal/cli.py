"""COMMODEX entry point.

    python -m finalterminal                  launch the terminal
    python -m finalterminal migrate          rebuild DuckDB from the legacy sources
    python -m finalterminal refresh          pull live boards from eSignal
    python -m finalterminal status           what the store currently holds
    python -m finalterminal render "API4 CRV GO"
                                        print one screen to stdout

`render` exists so every screen can be checked without a TTY - useful in
a terminal that will not attach, and the way the views here were
verified against the real archive.
"""
from __future__ import annotations

import argparse
import sys

from rich.console import Console

from .data import StoreLockedError, open_store


def cmd_migrate(args) -> int:
    from .data.migrate import main as migrate_main
    return migrate_main(force=getattr(args, "force", False))


def _status(_args) -> int:
    console = Console()
    store = open_store()
    try:
        coverage = store.coverage()
        console.print("[bold #ff9f1c]COMMODEX store[/]")
        if coverage.empty:
            console.print("[#ff5c5c]empty - run: python -m finalterminal migrate[/]")
            return 1
        console.print(coverage.to_string(index=False))
        console.print(f"\ncurve_history : {store.count('curve_history'):,} rows")
        console.print(f"quotes        : {store.count('quotes'):,} rows")

        log = store.sql("SELECT * FROM migration_log ORDER BY ran_at DESC LIMIT 5")
        if not log.empty:
            console.print("\n[bold]recent migrations[/]")
            console.print(log.to_string(index=False))
        return 0
    finally:
        store.close()


def _refresh(_args) -> int:
    """One board poll - the same thing the desktop app does every 5 min."""
    from .data.boards import OPEN_WINDOW_END, poll_boards, to_local

    console = Console()
    store = open_store()
    try:
        result = poll_boards(store, progress=lambda m: console.print(f"[#8a8f98]{m}[/]"))
        local = to_local(result.started_at)
        console.print(f"\n[bold #ff9f1c]board poll[/] {local:%Y-%m-%d %H:%M %Z}")
        if result.closed:
            console.print(f"  [#8a8f98]{result.summary()}[/]")
        for key, rows in result.boards.items():
            capture = result.opens[key]
            export = result.exports.get(key, {})
            if capture.recorded:
                opens = f"[#3ddc84]{capture.recorded:>3} opens captured[/]"
            elif capture.confirmed:
                opens = f"[#8a8f98]{capture.confirmed:>3} opens confirmed[/]"
            else:
                opens = f"[#8a8f98]no opens ({capture.reason})[/]"
            if capture.deferred:
                opens += (f"  [#ff9f1c]{capture.deferred} waiting - board still "
                          f"shows yesterday's change[/]")
            if capture.discrepancies:
                opens += (f"  [#ff5c5c]{capture.discrepancies} moved since first "
                          f"capture (max {capture.max_difference:.4f})[/]")
            book = ("written" if export.get("written") else
                    "[#ff5c5c]LOCKED - close it in Excel[/]" if export.get("locked") else
                    f"[#ff5c5c]{export['error']}[/]" if export.get("error") else
                    "up to date")
            console.print(f"  [#ff9f1c]{key:<6}[/] {rows:>4} rows   {opens}   curve file {book}")
        for key, reason in result.failures.items():
            console.print(f"  [#ff5c5c]{key:<6} {reason}[/]")
        if result.trade_date is None and not result.closed:
            console.print(f"\n[#8a8f98]Opens are only captured on weekdays before "
                          f"{OPEN_WINDOW_END:%H:%M} Zurich time: after that the boards "
                          f"may already show tomorrow's open.[/]")
        console.print(f"\n[#ff9f1c]curve_history[/]: {result.derived:,} points derived")

        from .data.yahoo_sync import poll_yahoo, sync_yahoo
        yahoo = sync_yahoo(store, progress=lambda m: console.print(f"\n[#8a8f98]{m}[/]"))
        console.print("\n[bold #ff9f1c]Yahoo front months[/]")
        for key, stats in yahoo.synced.items():
            book = yahoo.exports.get(key, {})
            note = ("  [#ff5c5c]LOCKED - close it in Excel[/]" if book.get("locked")
                    else "")
            console.print(f"  [#ff9f1c]{key:<8}[/] {stats['incoming_days']:>6,} days "
                          f"{stats['incoming_first']} to {stats['incoming_last']}   "
                          f"[#3ddc84]+{stats['new']:,} new[/]"
                          + (f", {stats['changed']:,} revised" if stats["changed"] else "")
                          + note)
        if yahoo.current:
            console.print(f"  [#8a8f98]already current: {', '.join(yahoo.current)}[/]")
        for key, reason in yahoo.refused.items():
            console.print(f"  [#ff5c5c]{key:<8} REFUSED - {reason}[/]")
        for key, reason in yahoo.failures.items():
            console.print(f"  [#ff5c5c]{key:<8} {reason}[/]")
        fixed = {k: n for k, n in yahoo.repaired.items() if n}
        if fixed:
            console.print("  [#3ddc84]repaired from the front contract: " +
                          ", ".join(f"{k} {n}" for k, n in fixed.items()) + "[/]")

        from .data.worldbank import sync_worldbank
        worldbank = sync_worldbank(store)
        console.print("\n[bold #ff9f1c]World Bank monthly prices[/]  "
                      "[#8a8f98](no futures market - the Pink Sheet's monthly average)[/]")
        for key, month in worldbank.latest.items():
            stats = worldbank.synced.get(key)
            what = (f"[#3ddc84]+{stats['new']:,} new[/]"
                    + (f", {stats['changed']:,} revised" if stats["changed"] else "")
                    if stats else "[#8a8f98]current[/]")
            console.print(f"  [#ff9f1c]{key:<8}[/] to {month:%b %Y}   {what}")
        for key, reason in {**worldbank.refused, **worldbank.failures}.items():
            console.print(f"  [#ff5c5c]{key:<8} {reason}[/]")

        prices = poll_yahoo(store)
        console.print("\n[bold #ff9f1c]Yahoo front contracts[/]  "
                      "[#8a8f98](move against the contract's own previous settlement)[/]")
        for key, (contract, last, change) in sorted(prices.prices.items()):
            settle = last - change
            pct = f"{100.0 * change / settle:+6.2f}%" if settle else ""
            colour = "#3ddc84" if change > 0 else "#ff5c5c" if change < 0 else "#8a8f98"
            console.print(f"  [#ff9f1c]{key:<8}[/] {contract:<12} {last:>12,.4f}  "
                          f"[{colour}]{change:+12,.4f} {pct}[/]")
        for key, reason in prices.failures.items():
            console.print(f"  [#ff5c5c]{key:<8} {reason}[/]")

        from .data import lake
        report = lake.publish(main=store.conn)
        console.print(f"\n[#8a8f98]{report.summary()}[/]")
        return 1 if (result.failures or yahoo.failures or yahoo.refused
                     or worldbank.failures or worldbank.refused) else 0
    finally:
        store.close()


def _render(args) -> int:
    from .core.command import parse
    from .ui import views
    from .ui.app import DEFAULT_INSTRUMENT

    console = Console(width=args.width)
    store = open_store()
    try:
        command = parse(args.command, current=DEFAULT_INSTRUMENT)
        if command.error:
            console.print(f"[#ff5c5c]{command.error}[/]")
            return 1

        key = command.legs[0] if command.legs else DEFAULT_INSTRUMENT
        width, height = args.width, args.height

        from .core.fundamentals import is_fundamental
        if command.function == "FUND" or is_fundamental(key):
            renderable = views.render_fundamentals()
        elif command.function == "HELP":
            renderable = views.render_help()
        elif command.function == "MON":
            renderable = views.render_monitor(store, width)
        elif command.function == "CRV":
            method = next((a.lower() for a in command.args
                           if a.lower() in ("linear", "pchip", "cubic", "ns")),
                          "pchip")
            renderable = views.render_curve(store, key, width, height, method)
        elif command.function == "HIST":
            from .analytics.periods import parse_period
            from .core.tenor import parse_tenor_token
            rank = next((r for r in (parse_tenor_token(a) for a in command.args)
                         if r is not None), 0)
            renderable = views.render_history(store, key, width, height,
                                              parse_period(command.args), rank)
        elif command.function == "SEAS":
            years = next((int(a) for a in command.args if a.isdigit()), 10)
            renderable = views.render_seasonality(store, key, width, height, years)
        elif command.function == "SPD":
            renderable = views.render_spread(
                store, command.legs if command.is_spread else [], width, height)
        elif command.function == "NETBACK":
            origin = " ".join(command.args).title() if command.args else "Richards Bay"
            renderable = views.render_netback(store, width, height, origin)
        elif command.function == "DES":
            renderable = views.render_des(store, key)
        elif command.function == "QUAD":
            renderable = views.render_quad(store, key, width, height)
        elif command.function == "NEWS":
            renderable = views.render_news(command.legs, command.args, width)
        else:
            renderable = views.render_help()

        console.print(views.render_banner(store))
        console.print(renderable)
        return 0
    finally:
        store.close()


def _gui(_args) -> int:
    from .desktop.app import main as gui_main
    return gui_main()


def _tui(_args) -> int:
    from .ui.app import CommodexApp
    CommodexApp().run()
    return 0


def _bloomberg(args) -> int:
    """`bloomberg pull | load | status [KEYS]` - see data/bloomberg.py."""
    from .data import bloomberg

    console = Console()
    keys = [k.upper() for k in args.keys] or None
    unknown = [k for k in keys or [] if k not in bloomberg.SPECS]
    if unknown:
        console.print(f"[#ff5c5c]no Bloomberg series defined for {', '.join(unknown)}[/]")
        return 1
    say = lambda m: console.print(f"[#8a8f98]{m}[/]")  # noqa: E731
    if args.step == "status":
        raw = bloomberg.open_raw()
        try:
            done = bloomberg.fetched(raw)
            wanted_by_key = {k: len(bloomberg.SPECS[k].securities()) for k in bloomberg.ORDER}
        finally:
            raw.close()
        for key in [k for k in bloomberg.ORDER if not keys or k in keys]:
            mine = done[done["key"] == key]
            wanted = wanted_by_key[key]
            got = mine[mine["rows"] > 0]
            first = got["first"].min() if not got.empty else None
            console.print(f"  [#ff9f1c]{key:<6}[/] {len(mine):>4}/{wanted!s:<4} series fetched   "
                          f"{int(mine['rows'].sum()):>10,} settlements"
                          + (f"   from {first}" if first is not None else ""))
        return 0
    if args.step == "pull":
        try:
            result = bloomberg.pull(keys, progress=say)
        except bloomberg.BloombergUnavailable as exc:
            console.print(f"[#ff5c5c]{exc}[/]")
            return 1
        console.print(f"\n{len(result.fetched)} series, {result.points:,} settlements fetched; "
                      f"{result.skipped} already held; {len(result.missing)} with none")
        if result.stopped:
            console.print(f"[#ff5c5c]{result.stopped}[/]\nEverything fetched so far is kept; "
                          f"run the same command later to carry on.")
            return 1
        return 0
    store = open_store()
    try:
        bloomberg.load(store, keys, progress=say)
    finally:
        store.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="finalterminal",
                                     description="Meridian by WSI Resources - commodity & markets terminal (successor to COMMODEX / PTV3)")
    # dest is "action", not "command": the render subparser has its own
    # positional called "command" and the two would collide.
    sub = parser.add_subparsers(dest="action")

    sub.add_parser("gui", help="launch the desktop terminal (default)")
    sub.add_parser("tui", help="launch the in-terminal version")
    migrate = sub.add_parser(
        "migrate", help="sync DuckDB to the Excel workbooks and SQLite")
    migrate.add_argument(
        "--force", action="store_true",
        help="load a workbook even if it would shrink the archive or rewrite "
             "many existing values")
    sub.add_parser("status", help="summarise what the store holds")
    sub.add_parser("refresh", help="poll the eSignal boards once: snapshot, "
                                   "capture the day's opens, update the curve files")

    bloomberg = sub.add_parser(
        "bloomberg", help="one-off curve history backfill from a Bloomberg Terminal")
    bloomberg.add_argument("step", choices=["pull", "load", "status"],
                           help="pull: fetch from the Terminal into data/bloomberg/raw.duckdb; "
                                "load: into the store and the curve files; status: what is fetched")
    bloomberg.add_argument("keys", nargs="*", help="boards, e.g. API4 BRN (default: all)")

    render = sub.add_parser("render", help="print one screen to stdout")
    render.add_argument("command", help='e.g. "API4 CRV GO"')
    render.add_argument("--width", type=int, default=150)
    render.add_argument("--height", type=int, default=46)

    ptv3 = sub.add_parser(
        "ptv3", help="bring Personal Terminal V3's data in (PTV3 is only ever read)")
    ptv3.add_argument("mode", choices=["sync", "import", "check"],
                      help="sync: add PTV3 rows Meridian lacks; import: full verified "
                           "copy (replaces Meridian's stores); check: is PTV3's store free?")
    ptv3.add_argument("--yes", action="store_true", help="confirm a full import")

    lake = sub.add_parser("lake", help="the Parquet lake agents read (lake/)")
    lake.add_argument("step", choices=["publish", "status"])
    lake.add_argument("--force", action="store_true", help="rewrite every file")

    sub.add_parser("mcp", help="run the MCP server for Claude / agents (stdio)")

    collect = sub.add_parser("collect", help="the background collector: updates every store "
                                             "every 5 minutes and publishes the lake")
    collect.add_argument("--once", action="store_true", help="one update, then exit")
    collector = sub.add_parser("collector", help="the collector: status | install | uninstall | start | stop")
    collector.add_argument("step", nargs="?", default="status",
                           choices=["status", "install", "uninstall", "start", "stop"])

    # The equities section brings its own `eq ...` command group. It has
    # its own DuckDB file and never touches the commodity store, so it
    # runs whether or not that store is locked by a live window.
    from .equities.cli import register as register_equities
    register_equities(sub)

    # Headlines: its own DuckDB file as well (data/news.duckdb).
    from .news.cli import register as register_news
    register_news(sub)

    # Fundamentals (gas storage): data/fundamentals.duckdb.
    from .fundamentals.cli import register as register_fund
    register_fund(sub)

    return parser


def _report_locked(exc: StoreLockedError) -> int:
    """DuckDB allows one writer, so a running app locks out the CLI."""
    console = Console(stderr=True)
    console.print("[#ff5c5c]The COMMODEX store is in use by another "
                  "process.[/]")
    console.print("\nDuckDB allows a single read-write connection, so a "
                  "running desktop app\nholds the file exclusively. Either:")
    console.print("  - close the COMMODEX window and re-run this command, or")
    console.print("  - use the running app itself (the same screens are "
                  "available there).")
    console.print(f"\n[#8a8f98]{exc}[/]")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    def _equities(args) -> int:
        from .equities.cli import main as equities_main
        return equities_main(args)

    def _news(args) -> int:
        from .news.cli import main as news_main
        return news_main(args)

    def _fund(args) -> int:
        from .fundamentals.cli import main as fund_main
        return fund_main(args)

    def _ptv3(args) -> int:
        from .data import ptv3, lake
        if args.mode == "check":
            for name in ptv3.DATABASES:
                path = ptv3.PTV3_DATA / name
                state = "absent" if not path.exists() else (
                    "LOCKED (PTV3 is running)" if ptv3.is_locked(path) else "free")
                print(f"{name:<24} {state}")
            return 0
        if args.mode == "import" and not args.yes:
            print("A full import replaces Meridian's stores with PTV3's (the old ones are "
                  "kept as .bak). Re-run with --yes.")
            return 1
        reports = ptv3.run("full" if args.mode == "import" else "delta")
        bad = 0
        for r in reports:
            added = sum(r.added.values())
            print(f"{r.database:<24} {'ok' if r.ok else 'FAILED'}  +{added:,} rows"
                  + (f"  ({r.error})" if r.error else ""))
            bad += not r.ok
        print(lake.publish_from_files().summary())
        return 1 if bad else 0

    def _lake(args) -> int:
        from .data import lake
        if args.step == "publish":
            print(lake.publish_from_files(force=args.force).summary())
        else:
            import json
            print(json.dumps(json.loads((lake.LAKE_DIR / "manifest.json").read_text()), indent=1))
        return 0

    def _mcp(args) -> int:
        from .mcp_server import main as mcp_main
        mcp_main()
        return 0

    def _collect(args) -> int:
        from .collector import run
        return run(once=args.once)

    def _collector(args) -> int:
        from .collector import main as collector_main
        return collector_main([args.step])

    handlers = {
        "collect": _collect,
        "collector": _collector,
        "ptv3": _ptv3,
        "lake": _lake,
        "mcp": _mcp,
        None: _gui,               # bare `python -m finalterminal` opens the desktop app
        "gui": _gui,
        "tui": _tui,
        "migrate": cmd_migrate,
        "status": _status,
        "refresh": _refresh,
        "bloomberg": _bloomberg,
        "render": _render,
        "eq": _equities,
        "news": _news,
        "fund": _fund,
    }
    try:
        return handlers[args.action](args)
    except StoreLockedError as exc:
        return _report_locked(exc)


if __name__ == "__main__":
    sys.exit(main())
