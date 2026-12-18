"""The background collector: Meridian's only writer.

    python -m finalterminal collect             run (one instance; started at logon)
    python -m finalterminal collector status    is it running, when did it last update
    python -m finalterminal collector install   start it at every Windows logon
    python -m finalterminal collector uninstall
    python -m finalterminal collector stop      ask it to finish and exit

Every 5 minutes from 08:00 to 20:00 and every 15 minutes overnight it opens the DuckDB stores, updates
them, publishes what changed to `lake/` and closes them again:

    every cycle   eSignal boards, Yahoo front contracts, news feeds that are due,
                  equity quotes, MARKETS prices (WEI / CMDTY)
    hourly        Yahoo histories + World Bank, fundamentals (AGSI gas, Kaub,
                  S&D workbooks), equity daily bars, ECO calendar, 10y MARKETS history
    6-hourly      CFTC COT, EIA via FRED

The desktop app never writes: it reads the lake, and its refresh keys leave a
request (`data/collector.request`) that starts a cycle at once. State is in
`data/collector.json`, the log in `data/collector.log`.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .core.config import DATA_DIR, PROJECT_ROOT

CYCLE_MINUTES = 5            # 08:00-20:00 local time
QUIET_MINUTES = 15           # 20:00-08:00
DAY_HOURS = (8, 20)
HOURLY = 3600
STATE_FILE = DATA_DIR / "collector.json"
LOCK_FILE = DATA_DIR / "collector.lock"
REQUEST_FILE = DATA_DIR / "collector.request"
STOP_FILE = DATA_DIR / "collector.stop"
LOG_FILE = DATA_DIR / "collector.log"
STARTUP_LNK = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup" \
    / "Meridian Collector.lnk"
OLD_STARTUP_LNK = STARTUP_LNK.with_name("Final Terminal Collector.lnk")
VENV = Path(os.environ.get("USERPROFILE", Path.home())) / ".finalterminal" / "venv" / "Scripts"

log = logging.getLogger("finalterminal.collector")


def _utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# --- single instance -------------------------------------------------------------
class _Lock:
    """An exclusive lock on data/collector.lock for the collector's lifetime."""

    def __init__(self):
        self.fh = None

    def acquire(self) -> bool:
        import msvcrt
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.fh = open(LOCK_FILE, "a+")
        try:
            msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            self.fh.close()
            self.fh = None
            return False


def is_running() -> bool:
    lock = _Lock()
    if lock.acquire():
        lock.fh.close()
        return False
    return True


def read_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_state(state: dict) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, default=str), encoding="utf-8")
    for _ in range(20):
        try:
            os.replace(tmp, STATE_FILE)
            return
        except PermissionError:
            time.sleep(0.1)


STUCK_MINUTES = 15          # a cycle takes about a minute, an hourly one two to three


def stuck_since(state: dict, now: datetime | None = None) -> str | None:
    """When a live collector stopped making progress (ISO, UTC), or None: an
    update running, or one overdue, for more than STUCK_MINUTES."""
    key = "cycle_started" if state.get("status") == "updating" else "next_cycle"
    try:
        since = datetime.fromisoformat(state[key])
    except (KeyError, TypeError, ValueError):
        return None
    late = (now or datetime.now(timezone.utc)) - since
    return state[key] if late.total_seconds() > STUCK_MINUTES * 60 else None


def request(what: dict | None = None) -> None:
    """Ask the running collector for a cycle now (the app's refresh keys).
    `what` may add {"equity_symbol": "NVDA"} or {"reimport": true}."""
    pending = {}
    try:
        pending = json.loads(REQUEST_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    pending.update(what or {})
    pending["at"] = _utcnow()
    REQUEST_FILE.write_text(json.dumps(pending), encoding="utf-8")


def start_detached() -> bool:
    """Start the collector in the background if it is not running."""
    if is_running():
        return False
    exe = VENV / "pythonw.exe"
    if not exe.exists():
        exe = Path(sys.executable).with_name("pythonw.exe")
    flags = 0x00000008 | 0x00000200          # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([str(exe), "-m", "finalterminal", "collect"], cwd=str(PROJECT_ROOT),
                     creationflags=flags, close_fds=True)
    return True


# --- one cycle -------------------------------------------------------------------------
def _step(results: dict, name: str, fn):
    t = time.time()
    try:
        out = fn()
        text = out.summary() if hasattr(out, "summary") else (out if isinstance(out, str) else "ok")
        results[name] = f"{text} ({time.time() - t:.0f}s)".strip()
        log.info("%s: %s", name, results[name])
        return out
    except Exception as exc:
        results[name] = f"FAILED {type(exc).__name__}: {' '.join(str(exc).split())[:200]}"
        log.exception("%s failed", name)
        return None


def cycle(state: dict, req: dict) -> dict:
    from .data import lake
    from .data.store import open_store
    from .data.boards import poll_boards
    from .data.yahoo_sync import poll_yahoo, sync_yahoo
    from .data.worldbank import sync_worldbank
    from .equities import service as eq_service
    from .equities.store import open_equity_store
    from .fundamentals.service import sync_all
    from .fundamentals.store import open_fundamentals_store
    from .news import refresh as news_refresh
    from .news.store import open_news_store
    from . import markets

    now = time.time()
    hourly = now - state.get("last_hourly", 0) >= HOURLY or bool(req)
    results: dict[str, str] = {}
    stores = {}
    for name, opener in (("main", open_store), ("fundamentals", open_fundamentals_store),
                         ("news", open_news_store), ("equities", open_equity_store)):
        try:
            stores[name] = opener()
        except Exception as exc:                  # e.g. `migrate` running from a console
            results[f"open {name}"] = f"FAILED {type(exc).__name__}: {str(exc)[:160]}"
            log.error("cannot open %s: %s", name, exc)
    try:
        main = stores.get("main")
        if main is not None:
            _step(results, "boards", lambda: poll_boards(main))
            if hourly:
                _step(results, "yahoo history", lambda: sync_yahoo(main))
                _step(results, "world bank", lambda: sync_worldbank(main))
            _step(results, "yahoo fronts", lambda: poll_yahoo(main))
        if "news" in stores:
            _step(results, "news", lambda: news_refresh(stores["news"], force=bool(req)))
        if "fundamentals" in stores and (hourly or req.get("reimport")):
            _step(results, "fundamentals", lambda: sync_all(
                stores["fundamentals"], force=bool(req), reimport=bool(req.get("reimport"))))
        if "equities" in stores:
            eq = stores["equities"]
            _step(results, "equities", lambda: eq_service.refresh(eq, with_bars=hourly))
            if req.get("equity_symbol"):
                _step(results, "equity " + req["equity_symbol"],
                      lambda: eq_service.refresh_symbol(eq, req["equity_symbol"]))
        _step(results, "markets", lambda: markets.update_prices(lake.LAKE_DIR, full=hourly))
        slow = state.setdefault("markets_slow", {})
        _step(results, "markets slow", lambda: "; ".join(markets.update_slow(lake.LAKE_DIR, slow)) or "nothing due")
        _step(results, "lake", lambda: lake.publish(
            main=getattr(stores.get("main"), "conn", None),
            fundamentals=getattr(stores.get("fundamentals"), "conn", None),
            news=getattr(stores.get("news"), "conn", None),
            equities=getattr(stores.get("equities"), "conn", None)))
    finally:
        for s in stores.values():
            try:
                s.close()
            except Exception:
                pass
    if hourly:
        state["last_hourly"] = now
    return results


def cycle_minutes(when: datetime | None = None) -> int:
    """5 minutes between 08:00 and 20:00 (this computer's clock), 15 otherwise."""
    hour = (when or datetime.now()).hour
    return CYCLE_MINUTES if DAY_HOURS[0] <= hour < DAY_HOURS[1] else QUIET_MINUTES


def _next_mark(now: float) -> float:
    """20 s past the next 5-minute mark by day, the next quarter hour by night.
    Marks follow the local clock, so 08:00 and 20:00 are always marks."""
    local = datetime.fromtimestamp(now)
    step = cycle_minutes(local)
    minute = (local.minute // step + 1) * step
    base = local.replace(minute=0, second=0, microsecond=0).timestamp()
    return base + minute * 60 + 20


def _setup_logging() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=3,
                                                   encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    for noisy in ("yfinance", "urllib3", "peewee", "httpx", "openbb"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def run(once: bool = False) -> int:
    if sys.stdout is None or sys.stderr is None:          # pythonw: no console
        sys.stdout = sys.stderr = open(os.devnull, "w")
    _setup_logging()
    lock = _Lock()
    if not lock.acquire():
        print("The collector is already running.")
        return 0
    STOP_FILE.unlink(missing_ok=True)
    state = read_state()
    state.update(pid=os.getpid(), started=_utcnow(), status="starting")
    log.info("collector started, pid %s", os.getpid())
    try:
        while True:
            req = {}
            try:
                req = json.loads(REQUEST_FILE.read_text(encoding="utf-8"))
                REQUEST_FILE.unlink(missing_ok=True)
            except (OSError, ValueError):
                pass
            state.update(status="updating", cycle_started=_utcnow(), heartbeat=_utcnow())
            _write_state(state)
            t = time.time()
            results = cycle(state, req)
            state.update(status="idle", cycle_finished=_utcnow(), cycle_seconds=round(time.time() - t),
                         results=results, heartbeat=_utcnow(),
                         failures=[k for k, v in results.items() if v.startswith("FAILED")])
            due = _next_mark(time.time())
            state["next_cycle"] = datetime.fromtimestamp(due, timezone.utc).replace(microsecond=0).isoformat()
            _write_state(state)
            if once:
                return 0
            while time.time() < due:
                if STOP_FILE.exists():
                    STOP_FILE.unlink(missing_ok=True)
                    log.info("stop requested")
                    return 0
                if REQUEST_FILE.exists():
                    break
                time.sleep(2)
                if int(time.time()) % 60 < 2:
                    state["heartbeat"] = _utcnow()
                    _write_state(state)
    finally:
        state.update(status="stopped", heartbeat=_utcnow())
        _write_state(state)
        log.info("collector stopped")


# --- startup shortcut ---------------------------------------------------------------
def install() -> str:
    exe = VENV / "pythonw.exe"
    OLD_STARTUP_LNK.unlink(missing_ok=True)          # the pre-Meridian name
    ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{STARTUP_LNK}');"
          f"$s.TargetPath='{exe}';$s.Arguments='-m finalterminal collect';"
          f"$s.WorkingDirectory='{PROJECT_ROOT}';$s.Description='Meridian data collector - WSI Resources';$s.IconLocation='{PROJECT_ROOT / 'finalterminal' / 'desktop' / 'assets' / 'meridian.ico'},0';"
          f"$s.WindowStyle=7;$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    return str(STARTUP_LNK)


def uninstall() -> bool:
    OLD_STARTUP_LNK.unlink(missing_ok=True)
    if STARTUP_LNK.exists():
        STARTUP_LNK.unlink()
        return True
    return False


def status_text() -> str:
    st = read_state()
    lines = ["Meridian data collector (WSI Resources)",
             f"running:      {'yes' if is_running() else 'no'}",
             f"at logon:     {'yes' if STARTUP_LNK.exists() else 'no'} ({STARTUP_LNK})",
             f"status:       {st.get('status', '-')}",
             f"last update:  {st.get('cycle_finished', '-')} UTC ({st.get('cycle_seconds', '-')} s)",
             f"next update:  {st.get('next_cycle', '-')} UTC"]
    for k, v in (st.get("results") or {}).items():
        lines.append(f"  {k:<16} {v}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "status"
    if cmd == "install":
        print("collector starts at every logon:", install())
        if start_detached():
            print("and it is starting now.")
    elif cmd == "uninstall":
        print("removed" if uninstall() else "was not installed")
    elif cmd == "stop":
        STOP_FILE.write_text("stop", encoding="utf-8")
        print("asked the collector to stop (it finishes the current update first)")
    elif cmd == "start":
        print("started" if start_detached() else "already running")
    else:
        print(status_text())
    return 0
