"""The amber terminal's command pages, in the PTV3 desktop's look.

    WEI / ECO / CMDTY   the MARKETS pages - desktop/markets_panels.py (read from the lake)
    CN NVDA             company news (Yahoo, fetched live), with the article preview on the right

Data comes from `finalterminal.amber` - the amber terminal's own data layer
(OpenBB + yfinance, FRED, CFTC, BLS, SEC, ccxt). Everything loads on a worker
thread, so the window never freezes while a page fetches.
"""
from __future__ import annotations

import html
import math
import webbrowser

import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

from .charts import to_epoch
from .models import Column, FrameModel, make_table
from .panels import Panel, _split
from .theme import ACCENT, BAND, MUTED, NEGATIVE, POSITIVE, SECONDARY, TEXT


# --- background loading ---------------------------------------------------------
class _Signals(QtCore.QObject):
    done = QtCore.Signal(int, object, object)   # seq, result, error


class _Job(QtCore.QRunnable):
    def __init__(self, seq: int, fn, signals: _Signals):
        super().__init__()
        self.seq, self.fn, self.signals = seq, fn, signals

    def run(self) -> None:
        try:
            result, error = self.fn(), None
        except Exception as exc:          # shown on the page, never raised into Qt
            result, error = None, f"{type(exc).__name__}: {exc}"
        self.signals.done.emit(self.seq, result, error)


class AmberPanel(Panel):
    """A panel whose content is fetched off the UI thread.

    Subclasses implement `fetch(args)` (worker thread, returns data) and
    `render(data)` (UI thread). A newer request makes an older answer stale.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._seq = 0
        self._signals = _Signals()
        self._signals.done.connect(self._on_done)
        self.outer = QtWidgets.QVBoxLayout(self)
        self.outer.setContentsMargins(6, 6, 6, 6)
        head = QtWidgets.QHBoxLayout()
        self.heading = QtWidgets.QLabel(self.title)
        self.heading.setObjectName("screenTitle")
        self.note = QtWidgets.QLabel("")
        self.note.setStyleSheet(f"color: {MUTED};")
        self.note.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(self.heading)
        head.addStretch()
        head.addWidget(self.note)
        self.outer.addLayout(head)

    def load(self, args) -> None:
        self._seq += 1
        seq = self._seq
        self.note.setText("loading ...")
        QtCore.QThreadPool.globalInstance().start(_Job(seq, lambda: self.fetch(args), self._signals))

    @QtCore.Slot(int, object, object)
    def _on_done(self, seq, result, error) -> None:
        if seq != self._seq:
            return
        if error:
            self.note.setText(error[:160])
            self.note.setStyleSheet(f"color: {NEGATIVE};")
            self.status.emit(f"{self.title}: {error}")
            return
        self.note.setStyleSheet(f"color: {MUTED};")
        try:
            message = self.render(result) or ""
        except Exception as exc:
            message = f"display failed: {type(exc).__name__}: {exc}"
            self.note.setStyleSheet(f"color: {NEGATIVE};")
        self.note.setText(message)

    def fetch(self, args):
        raise NotImplementedError

    def render(self, data) -> str:
        raise NotImplementedError


def _nan(v) -> float:
    try:
        return float("nan") if v is None else float(v)
    except (TypeError, ValueError):
        return float("nan")


# --- CN -----------------------------------------------------------------------------
class CompanyNewsPanel(AmberPanel):
    title = "CN - Company news"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.model = FrameModel([
            Column("when", "Time", "text"), Column("source", "Source", "text"),
            Column("title", "Headline", "text"),
        ])
        self.table = make_table(self.model, stretch_column=2)
        self.table.selectionModel().currentRowChanged.connect(lambda cur, _p: self._preview(cur.row()))
        self.table.doubleClicked.connect(lambda idx: self._open(idx.row()))
        self.preview = QtWidgets.QTextBrowser()
        self.preview.setObjectName("newsPreview")
        self.preview.setOpenLinks(False)
        self.preview.anchorClicked.connect(lambda url: webbrowser.open(url.toString()))
        self.outer.addWidget(_split(QtCore.Qt.Orientation.Horizontal, self.table, self.preview,
                                    sizes=[760, 520]), 1)
        self._frame = pd.DataFrame()

    def update_view(self, store, key, legs, args) -> str:
        if not args:
            raise ValueError("CN <SYMBOL>, e.g. CN NVDA or EQ NVDA CN")
        sym = args[0].upper()
        self.heading.setText(f"CN {sym} - company news")
        self.load(sym)
        return f"CN {sym}"

    def fetch(self, sym):
        from ..amber import data
        df = data.news(sym).reset_index()
        return df

    def render(self, df) -> str:
        df = df.copy()
        df["when"] = pd.to_datetime(df.get("date"), errors="coerce").dt.strftime("%d %b %H:%M")
        if "source" not in df:
            df["source"] = df.get("publisher")
        self._frame = df
        self.model.set_frame(df)
        if len(df):
            self.table.selectRow(0)
        return f"{len(df)} stories - Enter / double-click opens the article"

    def _row(self, i):
        return self._frame.iloc[i] if 0 <= i < len(self._frame) else None

    def _preview(self, i) -> None:
        r = self._row(i)
        if r is None:
            return
        esc = lambda v: html.escape(str(v)) if v is not None and not (isinstance(v, float) and np.isnan(v)) else ""
        url = esc(r.get("url"))
        self.preview.setHtml(
            f"<div style='color:{ACCENT};font-size:15px;font-weight:bold'>{esc(r.get('title'))}</div>"
            f"<div style='color:{MUTED};margin:4px 0 10px'>{esc(r.get('source'))} · {esc(r.get('when'))}</div>"
            f"<div style='color:{TEXT}'>{esc(r.get('summary') or r.get('text'))}</div>"
            + (f"<p><a style='color:{SECONDARY}' href='{url}'>Open the article ↗</a></p>" if url else ""))

    def _open(self, i) -> None:
        r = self._row(i)
        url = r.get("url") if r is not None else None
        if isinstance(url, str) and url.startswith(("http://", "https://")):
            webbrowser.open(url)


from .markets_panels import CommodityPanel, EcoPanel, WorldPanel  # noqa: E402

AMBER_FUNCTIONS = {
    "WEI": WorldPanel, "ECO": EcoPanel, "CMDTY": CommodityPanel, "CN": CompanyNewsPanel,
}
MARKETS_PAGES = ("WEI", "ECO", "CMDTY")
AMBER_HELP = {
    "WEI": "World markets by section - indices, futures, FX, yields, crypto - with chart and news",
    "ECO": "Economic calendar for the next 7 days, the market's chart and macro news",
    "CMDTY": "Commodity futures by section (energy, metals, grains ...) with chart and news; CFTC COT; EIA",
    "CN": "Company news with preview: CN NVDA (also EQ NVDA CN)",
}
