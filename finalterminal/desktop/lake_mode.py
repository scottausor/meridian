"""The window reading the lake: stores, reloading, and the collector link.

Final Terminal's window does not collect or write any data. The background
collector (finalterminal/collector.py) updates the databases every 5 minutes
and publishes `lake/`. The window loads the lake into memory, notices each
new publish (the manifest's timestamp), reloads it on a worker thread and
swaps it in - so it never waits on the network or on a database lock.
"""
from __future__ import annotations

import json
import threading

from PySide6 import QtCore

from ..core.config import DATA_DIR
from ..data import lake
from ..data.store import LakeStore
from ..equities.store import EquityStore
from ..fundamentals.store import FundamentalsStore
from ..news.store import NewsStore

OPENED_FILE = DATA_DIR / "news_opened.json"     # the window's own: which headlines you opened


def _opened_ids() -> dict:
    try:
        return json.loads(OPENED_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _apply_opened(con) -> None:
    ids = _opened_ids()
    if not ids:
        return
    try:
        con.executemany("UPDATE news_items SET opened_at = ?::TIMESTAMP WHERE id = ?",
                        [(when, item) for item, when in ids.items()])
    except Exception:
        pass


def connections() -> dict:
    cons = {name: lake.load_app_connection(name) for name in lake.APP_TABLES}
    _apply_opened(cons["news"])
    return cons


def warm(store: LakeStore) -> None:
    """Pre-load every instrument's curve and its Spot frame (what MON and SPD ask for)."""
    from ..core.symbols import INSTRUMENTS
    for inst in INSTRUMENTS:
        try:
            store.tenor_frame(inst.key, 0)
        except Exception:
            pass


def build_stores() -> dict:
    cons = connections()
    main = LakeStore(cons["main"])
    news = NewsStore(cons["news"], read_only=True)
    _remember_opened(news)
    return {"store": main,
            "fund_store": FundamentalsStore(cons["fundamentals"], read_only=True),
            "news_store": news,
            "equity_store": EquityStore(cons["equities"], read_only=True)}


def _remember_opened(news: NewsStore) -> None:
    """Opening a headline dims it, and stays dimmed after a reload."""
    original = news.mark_opened

    def mark_opened(item_id, when=None):
        from datetime import datetime
        when = when or datetime.now()
        try:
            original(item_id, when)
        except Exception:
            pass
        ids = _opened_ids()
        ids[str(item_id)] = when.isoformat(sep=" ", timespec="seconds")
        try:
            OPENED_FILE.write_text(json.dumps(ids), encoding="utf-8")
        except OSError:
            pass

    news.mark_opened = mark_opened


class LakeWatcher(QtCore.QObject):
    """Checks every 10 s for a new publish; reloads off the UI thread."""

    reloaded = QtCore.Signal(object)       # {"main": con, ...} plus "warm": LakeStore
    failed = QtCore.Signal(str)            # why a reload failed; the next check tries again

    def __init__(self, parent=None):
        super().__init__(parent)
        self.version = lake.lake_version()
        self._busy = False
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(10_000)
        self.timer.timeout.connect(self.check)
        self.timer.start()

    def check(self) -> None:
        version = lake.lake_version()
        if self._busy or version == self.version:
            return
        self._busy = True
        threading.Thread(target=self._load, args=(version,), daemon=True).start()

    def _load(self, version) -> None:
        try:
            cons = connections()
            warmed = LakeStore(cons["main"].cursor())
            warm(warmed)
            cons["warm"] = warmed
        except Exception as exc:
            self._busy = False
            self.failed.emit(f"{type(exc).__name__}: {exc}")
            return
        self.version = version
        self.reloaded.emit(cons)

    def done(self) -> None:
        self._busy = False
