"""NEWS (F12): headlines from the wires, the commodity press and coal searches.

One table, newest first, one row per story. Topic buttons across the top
(coal, oil, gas, ... macro, China, geopolitics), a source filter and a
search box; the reading pane on the right shows the story's summary where the
feed has one (Final Terminal: PTV3 had it as a band underneath). Enter or double-click opens the article in the default browser -
paywalled ones (Bloomberg, FT, WSJ) with the subscriptions logged in
there. Opened headlines dim; ones from the last half hour are lit.

The store is `data/news.duckdb` (commodex.news), refreshed every
REFRESH_MINUTES by NewsRefreshWorker off the UI thread.
"""
from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone

import pandas as pd
from PySide6 import QtCore, QtGui, QtWidgets

from ..news import NewsRefreshResult, refresh, resolve_filter
from ..news import topics as T
from .models import Column, FrameModel, make_table
from .theme import ACCENT, BORDER, MUTED, PANEL, RAISED, SECONDARY, TEXT

try:
    from zoneinfo import ZoneInfo
    LOCAL_TZ = ZoneInfo("Europe/Zurich")
except Exception:                        # pragma: no cover - tzdata missing
    LOCAL_TZ = None

FRESH_MINUTES = 30
FILTERS = (T.ALL, T.COMMODITIES) + tuple(t.code for t in T.TOPICS)
# "&&": a single & would be read as a keyboard-mnemonic marker.
_BUTTON_TEXT = {T.ALL: "ALL", T.COMMODITIES: "COMMODITIES", "GAS": "GAS && LNG",
                "POWER": "POWER", "AGS": "AGS", "GEO": "GEOPOLITICS"}

PANEL_STYLE = f"""
QPushButton#topicButton {{
    background-color: {PANEL};
    color: {MUTED};
    border: 1px solid {BORDER};
    padding: 4px 8px;
    font-size: 11px;
}}
QPushButton#topicButton:hover {{ border: 1px solid {ACCENT}; color: {ACCENT}; }}
QPushButton#topicButton:checked {{
    border: 1px solid {ACCENT};
    color: {ACCENT};
    background-color: {RAISED};
}}
QPushButton#refreshNews {{
    background-color: {PANEL};
    color: {TEXT};
    border: 1px solid {BORDER};
    padding: 4px 10px;
}}
QPushButton#refreshNews:hover {{ border: 1px solid {ACCENT}; color: {ACCENT}; }}
QComboBox {{
    background-color: {PANEL};
    color: {TEXT};
    border: 1px solid {BORDER};
    padding: 3px 8px;
    min-width: 150px;
}}
QComboBox QAbstractItemView {{
    background-color: {PANEL};
    color: {TEXT};
    selection-background-color: {RAISED};
    selection-color: {ACCENT};
}}
QTextBrowser#newsPreview {{
    background-color: {PANEL};
    border: 1px solid {BORDER};
    padding: 6px;
}}
"""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def local_time(stamp) -> pd.Timestamp:
    stamp = pd.Timestamp(stamp)
    if LOCAL_TZ is None:
        return stamp
    return stamp.tz_localize("UTC").tz_convert(LOCAL_TZ)


def time_label(stamp, today=None) -> str:
    """21:40 for today (Zurich time), 28 Sep 21:40 before that."""
    local = local_time(stamp)
    today = today or local_time(_utc_now()).date()
    return f"{local:%H:%M}" if local.date() == today else f"{local:%d %b %H:%M}"


def topics_label(value: str) -> str:
    return " ".join(T.label(code) for code in value.strip(",").split(",") if code)


class NewsModel(FrameModel):
    """Headline table: lit while fresh, dimmed once opened."""

    def data(self, index, role=QtCore.Qt.ItemDataRole.DisplayRole):
        if role == QtCore.Qt.ItemDataRole.ForegroundRole and index.isValid():
            row = self._frame.iloc[index.row()]
            key = self.columns[index.column()].key
            if row.get("opened"):
                return QtGui.QColor(MUTED)
            if key == "source":
                return QtGui.QColor(SECONDARY)
            if key in ("time", "topic_text"):
                return QtGui.QColor(MUTED)
            if key == "title" and row.get("fresh"):
                return QtGui.QColor(ACCENT)
            return QtGui.QColor(TEXT)
        if role == QtCore.Qt.ItemDataRole.ToolTipRole and index.isValid():
            row = self._frame.iloc[index.row()]
            return f"{row['title']}\n{row['source']} - {row['feed']}\n{row['link']}"
        return super().data(index, role)


class NewsRefreshWorker(QtCore.QObject):
    """One news refresh off the UI thread, through its own connection."""

    finished = QtCore.Signal(object)

    def __init__(self, store, force: bool = False):
        super().__init__()
        self.store = store.thread_copy()      # taken on the UI thread
        self.force = force

    @QtCore.Slot()
    def run(self) -> None:
        try:
            result = refresh(self.store, force=self.force)
        except Exception as exc:
            result = NewsRefreshResult()
            result.failures["refresh"] = f"{type(exc).__name__}: {exc}"
        finally:
            self.store.close()
        self.finished.emit(result)


class NewsPanel(QtWidgets.QWidget):
    COLUMNS = [
        Column("time", "Time", "text", width=96),
        Column("source", "Source", "text", width=170),
        Column("title", "Headline", "text"),
        Column("topic_text", "Topics", "text", width=210),
    ]

    refresh_requested = QtCore.Signal()

    def __init__(self, news_store=None, error: str | None = None, parent=None):
        super().__init__(parent)
        self.news_store = news_store
        self.error = error
        self.topic = T.ALL
        self.search = ""
        self.source = None
        self._frame = pd.DataFrame()
        self._busy = False
        # Injectable so tests never launch a browser.
        self.open_url = lambda url: QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))
        self.setStyleSheet(PANEL_STYLE)

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(8, 6, 8, 6)

        top = QtWidgets.QHBoxLayout()
        self.title_label = QtWidgets.QLabel("NEWS")
        self.title_label.setObjectName("screenTitle")
        top.addWidget(self.title_label)
        top.addSpacing(10)

        self.topic_buttons = QtWidgets.QButtonGroup(self)
        self.topic_buttons.setExclusive(True)
        self._buttons: dict[str, QtWidgets.QPushButton] = {}
        for code in FILTERS:
            button = QtWidgets.QPushButton(_BUTTON_TEXT.get(code, code))
            button.setObjectName("topicButton")
            button.setCheckable(True)
            button.setToolTip(f"{T.label(code)} headlines   (NEWS {code})")
            button.clicked.connect(lambda _checked=False, c=code: self.set_topic(c))
            self.topic_buttons.addButton(button)
            self._buttons[code] = button
            top.addWidget(button)
        self._buttons[T.ALL].setChecked(True)
        top.addStretch()
        outer.addLayout(top)

        second = QtWidgets.QHBoxLayout()
        self.source_combo = QtWidgets.QComboBox()
        self.source_combo.setToolTip("Only one publisher")
        self.source_combo.currentIndexChanged.connect(self._on_source)
        self.search_box = QtWidgets.QLineEdit()
        self.search_box.setPlaceholderText("search headlines   e.g. richards bay, glencore, freight")
        self.search_box.setClearButtonEnabled(True)
        self._search_timer = QtCore.QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self._on_search)
        self.search_box.textChanged.connect(lambda _t: self._search_timer.start())
        self.refresh_button = QtWidgets.QPushButton("Refresh")
        self.refresh_button.setObjectName("refreshNews")
        self.refresh_button.setToolTip("Fetch every feed now (Ctrl+R); otherwise every "
                                       "5 minutes, Google News searches every 15")
        self.refresh_button.clicked.connect(self.refresh_requested.emit)
        second.addWidget(QtWidgets.QLabel("Source"))
        second.addWidget(self.source_combo)
        second.addSpacing(12)
        second.addWidget(self.search_box, 1)
        second.addSpacing(8)
        second.addWidget(self.refresh_button)
        outer.addLayout(second)

        self.model = NewsModel(self.COLUMNS)
        self.table = make_table(self.model, stretch_column=2)
        self.table.setToolTip("")
        self.table.activated.connect(self._open_index)       # Enter / double-click
        self.table.selectionModel().currentRowChanged.connect(
            lambda current, _prev: self._show_preview(current.row()))

        self.preview = QtWidgets.QTextBrowser()
        self.preview.setObjectName("newsPreview")
        self.preview.setOpenLinks(False)
        self.preview.anchorClicked.connect(lambda url: self.open_url(url.toString()))
        self.preview.setMinimumWidth(280)

        # Reading pane on the right (PTV3 had a band underneath the table).
        split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        split.addWidget(self.table)
        split.addWidget(self.preview)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([900, 560])
        outer.addWidget(split, 1)

        self.note = QtWidgets.QLabel("")
        self.note.setObjectName("note")
        self.note.setWordWrap(True)
        outer.addWidget(self.note)

    # --- the store ----------------------------------------------------------
    def set_store(self, store, error: str | None = None) -> None:
        self.news_store, self.error = store, error

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.refresh_button.setEnabled(not busy)
        self.refresh_button.setText("Refreshing..." if busy else "Refresh")

    # --- the command-bar entry point ---------------------------------------
    def update_view(self, store, key, legs, args) -> str:
        """`store` is the commodity store every screen gets; news has its own."""
        topic, search = resolve_filter(legs, args)
        self.topic = topic
        self.search = search or ""
        self._buttons.get(topic, self._buttons[T.ALL]).setChecked(True)
        self.search_box.blockSignals(True)
        self.search_box.setText(self.search)
        self.search_box.blockSignals(False)
        return self.reload()

    def set_topic(self, code: str) -> None:
        self.topic = code
        self._buttons[code].setChecked(True)
        self.reload()

    def _on_search(self) -> None:
        self.search = self.search_box.text().strip()
        self.reload()

    def _on_source(self, index: int) -> None:
        data = self.source_combo.itemData(index)
        if data != self.source:
            self.source = data
            self.reload()

    def reload(self) -> str:
        """Re-query with the current filters; keeps the selected story."""
        if self.news_store is None:
            self.model.set_frame(pd.DataFrame())
            self.preview.setHtml("")
            self.note.setText(self.error or "news unavailable")
            return "NEWS  unavailable"

        selected = self._selected_id()
        frame = self.news_store.headlines(topic=self.topic, source=self.source,
                                          search=self.search or None)
        self._fill_sources()
        now = _utc_now()
        if not frame.empty:
            today = local_time(now).date()
            # "~": the feed gave no date; this is when COMMODEX first saw it.
            frame["time"] = [time_label(s, today) if d else "~" + time_label(s, today)
                             for s, d in zip(frame["published_at"], frame["dated"])]
            frame["topic_text"] = [topics_label(t) for t in frame["topics"]]
            frame["opened"] = frame["opened_at"].notna()
            frame["fresh"] = frame["published_at"] >= now - timedelta(minutes=FRESH_MINUTES)
        self._frame = frame
        self.model.set_frame(frame)

        row = 0
        if selected is not None and not frame.empty:
            matches = frame.index[frame["id"] == selected]
            row = int(matches[0]) if len(matches) else 0
        if not frame.empty:
            self.table.selectRow(row)
            self._show_preview(row)
        else:
            self.preview.setHtml(f"<span style='color:{MUTED}'>No headlines match.</span>")

        self._update_note(len(frame))
        filt = T.label(self.topic)
        extra = f"  '{self.search}'" if self.search else ""
        extra += f"  {self.source}" if self.source else ""
        return f"NEWS  {filt}{extra}  {len(frame):,} headlines"

    def _fill_sources(self) -> None:
        sources = self.news_store.sources()
        self.source_combo.blockSignals(True)
        self.source_combo.clear()
        self.source_combo.addItem("All sources", None)
        # Busiest first: the wires and trade press lead, the long tail of
        # small publishers the coal searches turn up follows.
        for row in sources.sort_values(["items", "source"],
                                       ascending=[False, True]).itertuples():
            self.source_combo.addItem(f"{row.source}  ({row.items})", row.source)
        index = self.source_combo.findData(self.source) if self.source else 0
        self.source_combo.setCurrentIndex(max(index, 0))
        if index < 0:
            self.source = None
        self.source_combo.blockSignals(False)

    def _update_note(self, shown: int) -> None:
        status = self.news_store.feed_status()
        failed = {name: s["error"] for name, s in status.items() if s.get("error")}
        last = self.news_store.last_refresh()
        text = (f"{shown:,} headlines shown  |  {self.news_store.count():,} stored from "
                f"{len(status)} feeds")
        if last is not None:
            text += f"  |  last refresh {time_label(last)}"
        if failed:
            text += "  |  failing: " + ", ".join(f"{n} ({e})" for n, e in sorted(failed.items()))
        text += "  |  Enter or double-click opens the article in your browser"
        self.note.setText(text)

    # --- rows -----------------------------------------------------------------
    def _selected_id(self):
        row = self.table.currentIndex().row()
        if self._frame.empty or not 0 <= row < len(self._frame):
            return None
        return self._frame.iloc[row]["id"]

    def _show_preview(self, row: int) -> None:
        if self._frame.empty or not 0 <= row < len(self._frame):
            return
        item = self._frame.iloc[row]
        summary = html.escape(item["summary"] or "") if item["summary"] else (
            f"<span style='color:{MUTED}'>No summary in this feed - open the "
            f"article for the story.</span>")
        topics = topics_label(item["topics"]) or "untagged"
        self.preview.setHtml(
            f"<div style='color:{TEXT}; font-size:17px; font-weight:bold'>"
            f"{html.escape(item['title'])}</div>"
            f"<div style='color:{SECONDARY}; margin-top:8px'>{html.escape(item['source'])}</div>"
            f"<div style='color:{MUTED}; margin-top:2px'>"
            f"{local_time(item['published_at']):%A %d %B %Y, %H:%M}</div>"
            f"<div style='color:{MUTED}; margin-top:2px'>{html.escape(topics)}"
            f"  |  via {html.escape(item['feed'])}</div>"
            f"<hr style='border:0; border-top:1px solid {MUTED}'>"
            f"<p style='color:{TEXT}; font-size:14px; line-height:150%'>{summary}</p>"
            f"<p><a style='color:{ACCENT}; font-size:14px' "
            f"href='{html.escape(item['link'], quote=True)}'>Open the article in the browser ↗</a></p>")

    def _open_index(self, index: QtCore.QModelIndex) -> None:
        self.open_row(index.row())

    def open_row(self, row: int) -> None:
        if self._frame.empty or not 0 <= row < len(self._frame):
            return
        item = self._frame.iloc[row]
        self.open_url(item["link"])
        try:
            self.news_store.mark_opened(item["id"])
        except Exception:
            pass                              # dimming is a nicety
        self._frame.at[self._frame.index[row], "opened"] = True
        self.model.set_frame(self._frame)
        self.table.selectRow(row)
