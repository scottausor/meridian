"""Bloomberg-style function strip across the top of the window.

The command bar stays the fastest way in for anyone who knows the
grammar; this strip is for everything else - one click home, one click
to any screen, and an instrument picker so switching from API4 to NEWC
does not mean typing either.

It holds no logic of its own. Each button emits an action key and the
window decides what that means, so the strip can be rearranged without
touching the screens behind it, and neither the commodity nor the
equity side needs to know it exists.

Buttons are painted by hand rather than styled QPushButtons: the F-key
hint and the label want different colours and weights inside one
button, which QSS cannot express, and custom painting lets a button drop
its hint and keep its label when the window gets narrow.
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6 import QtCore, QtGui, QtWidgets

from ..core.command import FUNCTION_HELP
from ..equities.command import FUNCTION_HELP as EQUITY_HELP
from .theme import ACCENT, BACKGROUND, BORDER, MUTED, PANEL, POSITIVE, RAISED, TEXT

# Action keys the strip emits. Commodity screens emit their own function
# name (CRV, SEAS, ...), so the window can hand those straight to goto().
HOME = "HOME"
BACK = "BACK"
EQ_DASHBOARD = "EQ"
EQ_DETAIL = "EQD"
DOCK = "DOCK"
REFRESH = "REFRESH"
HELP = "HELP"

HOVER = "#232830"
ACTIVE_HINT = "#5c3d0a"     # the F-key hint on an amber, active button


@dataclass(frozen=True)
class NavAction:
    key: str                # emitted when pressed
    label: str
    hint: str = ""          # shortcut printed on the button, e.g. "F3"
    tip: str = ""
    tone: str = "normal"    # normal | home | go


ANALYSIS = "ANALYSIS"
# The four views behind the ANALYSIS key, toggled from the bar above them.
ANALYSIS_VIEWS = [
    NavAction("CRV", "CURVE", "", FUNCTION_HELP["CRV"]),
    NavAction("SPD", "SPREADS", "", FUNCTION_HELP["SPD"]),
    NavAction("SEAS", "SEASONALITY", "", FUNCTION_HELP["SEAS"]),
    NavAction("NETBACK", "NETBACK", "", FUNCTION_HELP["NETBACK"]),
]
ANALYSIS_KEYS = {a.key for a in ANALYSIS_VIEWS}

# Meridian's strip, left to right:
#   WEI CMDTY | instrument  DES HIST DAY ANALYSIS | FUND | EQ <symbol> | ECO NEWS
MARKET_ACTIONS = [
    NavAction("WEI", "WEI", "F2", "World markets by section, with chart and news - "
              "Meridian's opening screen (F2, Alt+Home)", tone="home"),
    NavAction("CMDTY", "CMDTY", "F3", "Commodity futures by section, with chart and news; "
              "CFTC COT; EIA"),
]

COMMODITY_ACTIONS = [
    NavAction("DES", "DES", "F4", FUNCTION_HELP["DES"] + " - with a 1-year chart"),
    NavAction("HIST", "HIST", "F5", FUNCTION_HELP["HIST"]),
    NavAction("DAY", "DAY", "F6", FUNCTION_HELP["DAY"]),
    NavAction(ANALYSIS, "ANALYSIS", "F7", "Curve, spreads, seasonality and netback - "
              "toggle on the bar above the chart; F7 again steps to the next view"),
]

FUND_ACTIONS = [
    NavAction("FUND", "FUND", "F8", FUNCTION_HELP["FUND"]),
]

EQUITY_ACTIONS = [
    NavAction(EQ_DASHBOARD, "EQ", "F9", EQUITY_HELP["EQ"]),
    # The security on show - relabelled with its symbol, so the button says where it goes.
    NavAction(EQ_DETAIL, "NVDA", "F10", EQUITY_HELP["EQD"]),
]

CALENDAR_ACTIONS = [
    NavAction("ECO", "ECO", "F11", "Economic calendar, next 7 days, with chart and macro news"),
    NavAction("NEWS", "NEWS", "F12", FUNCTION_HELP["NEWS"]),
]

LEAD_ACTIONS: list[NavAction] = []      # Home is WEI (F2 / Alt+Home); back is Esc

TAIL_ACTIONS = [
    NavAction(DOCK, "DOCK", "^M", "Toggle the commodity watchlist dock - drag it onto "
              "a second monitor to keep it in view (Ctrl+M)"),
    NavAction(REFRESH, "REFRESH", "^R", "Ask the background collector for an update now "
              "(it also runs every 5 minutes, 15 overnight)   (Ctrl+R)", tone="go"),
    NavAction(HELP, "HELP", "F1", FUNCTION_HELP["HELP"]),
]

# Buttons that light up to show which screen is showing.
SCREEN_KEYS = ({a.key for a in MARKET_ACTIONS + COMMODITY_ACTIONS + FUND_ACTIONS
                + CALENDAR_ACTIONS} | {EQ_DASHBOARD, EQ_DETAIL, HELP})


class NavButton(QtWidgets.QAbstractButton):
    """One key on the strip: an F-key hint and a label, hand-painted."""

    PAD = 9
    GAP = 6
    HEIGHT = 26

    def __init__(self, action: NavAction, parent=None):
        super().__init__(parent)
        self.action = action
        self._label = action.label
        self._active = False

        # Never take focus: a click must leave the caret where it was,
        # usually in the command bar, so typing carries on uninterrupted.
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_Hover, True)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred,
                           QtWidgets.QSizePolicy.Policy.Fixed)
        self.setToolTip(self._tooltip())

    def _tooltip(self) -> str:
        tip = self.action.tip or self._label
        if self.action.hint and self.action.hint not in tip:
            tip = f"{tip}   [{self.action.hint}]"
        return tip

    # -- state ------------------------------------------------------------
    @property
    def label(self) -> str:
        return self._label

    @property
    def active(self) -> bool:
        return self._active

    def set_label(self, text: str) -> None:
        if text != self._label:
            self._label = text
            self.updateGeometry()
            self.update()

    def set_active(self, active: bool) -> None:
        if active != self._active:
            self._active = active
            self.update()

    # -- geometry ---------------------------------------------------------
    def _fonts(self) -> tuple[QtGui.QFont, QtGui.QFont]:
        label_font = QtGui.QFont(self.font())
        label_font.setBold(True)
        hint_font = QtGui.QFont(self.font())
        size = self.font().pointSizeF()
        if size > 0:
            hint_font.setPointSizeF(max(size - 1.5, 6.0))
        return label_font, hint_font

    def _widths(self) -> tuple[int, int]:
        label_font, hint_font = self._fonts()
        label = QtGui.QFontMetrics(label_font).horizontalAdvance(self._label)
        hint = (QtGui.QFontMetrics(hint_font).horizontalAdvance(self.action.hint)
                if self.action.hint else 0)
        return label, hint

    def _full_width(self) -> int:
        label, hint = self._widths()
        return self.PAD * 2 + label + (hint + self.GAP if hint else 0)

    def sizeHint(self) -> QtCore.QSize:
        return QtCore.QSize(self._full_width(), self.HEIGHT)

    def minimumSizeHint(self) -> QtCore.QSize:
        # Label only: on a narrow window the hint is what gives way.
        label, _ = self._widths()
        return QtCore.QSize(self.PAD * 2 + label, self.HEIGHT)

    # -- painting ---------------------------------------------------------
    def paintEvent(self, event) -> None:
        painter = QtGui.QPainter(self)
        rect = self.rect().adjusted(0, 0, -1, -1)
        hovered = self.underMouse() and self.isEnabled()

        if self._active:
            fill, edge = ACCENT, ACCENT
        elif self.isDown():
            fill, edge = BORDER, ACCENT
        elif hovered:
            fill, edge = HOVER, ACCENT
        else:
            fill, edge = RAISED, BORDER
        painter.fillRect(rect, QtGui.QColor(fill))
        painter.setPen(QtGui.QPen(QtGui.QColor(edge)))
        painter.drawRect(rect)

        if not self.isEnabled():
            label_colour = MUTED
        elif self._active:
            label_colour = BACKGROUND
        elif self.action.tone == "home":
            label_colour = ACCENT
        elif self.action.tone == "go":
            label_colour = POSITIVE
        else:
            label_colour = TEXT
        hint_colour = ACTIVE_HINT if self._active else MUTED

        label_font, hint_font = self._fonts()
        label_width, hint_width = self._widths()
        show_hint = bool(self.action.hint) and self.width() >= self._full_width()
        content = label_width + (hint_width + self.GAP if show_hint else 0)
        x = rect.left() + max((rect.width() - content) // 2, self.PAD // 2)

        if show_hint:
            painter.setFont(hint_font)
            painter.setPen(QtGui.QColor(hint_colour))
            painter.drawText(QtCore.QRect(x, rect.top(), hint_width, rect.height()),
                             int(QtCore.Qt.AlignmentFlag.AlignVCenter
                                 | QtCore.Qt.AlignmentFlag.AlignLeft),
                             self.action.hint)
            x += hint_width + self.GAP

        painter.setFont(label_font)
        painter.setPen(QtGui.QColor(label_colour))
        painter.drawText(QtCore.QRect(x, rect.top(), label_width + 2, rect.height()),
                         int(QtCore.Qt.AlignmentFlag.AlignVCenter
                             | QtCore.Qt.AlignmentFlag.AlignLeft),
                         self._label)
        painter.end()


class InstrumentPicker(QtWidgets.QComboBox):
    """A combo box that paints its own drop-down chevron.

    Styling a QComboBox with QSS hands its arrow to the stylesheet
    engine, which draws nothing at all unless given an image file - so a
    themed picker looks like a plain label and nobody knows to click it.
    Painting the chevron avoids shipping an image.
    """

    def paintEvent(self, event) -> None:
        # The list reads "Richards Bay Coal  ·  API4"; closed, the picker shows
        # just the ticker (its item data), so the strip stays compact.
        option = QtWidgets.QStyleOptionComboBox()
        self.initStyleOption(option)
        key = self.currentData()
        if key:
            option.currentText = str(key)
        styled = QtWidgets.QStylePainter(self)
        styled.drawComplexControl(QtWidgets.QStyle.ComplexControl.CC_ComboBox, option)
        styled.drawControl(QtWidgets.QStyle.ControlElement.CE_ComboBoxLabel, option)
        styled.end()
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        cx, cy = rect.right() - 9.5, rect.center().y() + 1.0
        chevron = QtGui.QPainterPath()
        chevron.moveTo(cx - 4.0, cy - 2.0)
        chevron.lineTo(cx + 4.0, cy - 2.0)
        chevron.lineTo(cx, cy + 3.0)
        chevron.closeSubpath()
        colour = ACCENT if self.underMouse() else MUTED
        painter.fillPath(chevron, QtGui.QBrush(QtGui.QColor(colour)))
        painter.end()


class NavBar(QtWidgets.QWidget):
    """The strip itself. Emits action keys; decides nothing."""

    triggered = QtCore.Signal(str)
    instrument_chosen = QtCore.Signal(str)

    def __init__(self, instruments: list[tuple[str, str]], parent=None):
        super().__init__(parent)
        self.setObjectName("navBar")
        # A plain QWidget subclass only paints a stylesheet background
        # when asked to.
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            QWidget {{ background-color: {PANEL}; }}
            QWidget#navBar {{ border-bottom: 1px solid {BORDER}; }}
            QLabel#navGroup {{
                color: {MUTED}; font-size: 10px; font-weight: bold;
                padding: 0 2px 0 4px;
            }}
            QFrame#navSep {{ background-color: {BORDER}; }}
            QComboBox#navInstrument {{
                background-color: {RAISED}; color: {ACCENT};
                border: 1px solid {BORDER}; padding: 2px 20px 2px 7px;
                font-weight: bold; min-height: 20px;
            }}
            QComboBox#navInstrument:hover {{ border: 1px solid {ACCENT}; }}
            QComboBox#navInstrument::drop-down {{ border: none; width: 14px; }}
            QComboBox#navInstrument QAbstractItemView {{
                background-color: {PANEL}; color: {TEXT};
                border: 1px solid {BORDER};
                selection-background-color: {ACCENT};
                selection-color: {BACKGROUND};
            }}
        """)

        self.buttons: dict[str, NavButton] = {}

        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(8, 4, 8, 5)
        row.setSpacing(3)

        for action in MARKET_ACTIONS:
            row.addWidget(self._button(action))
        row.addSpacing(6)
        row.addWidget(self._separator())

        self.instrument_combo = InstrumentPicker()
        self.instrument_combo.setAttribute(QtCore.Qt.WidgetAttribute.WA_Hover, True)
        self.instrument_combo.setCursor(
            QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
        self.instrument_combo.setObjectName("navInstrument")
        self.instrument_combo.setToolTip(
            "Instrument the commodity keys act on. Picking one re-runs the "
            "screen you are on for it, or opens its curve.")
        for key, name in instruments:
            # "API4 - Richards Bay Coal" -> "Richards Bay Coal  ·  API4"
            plain = name[len(key) + 3:] if name.startswith(f"{key} - ") else name
            self.instrument_combo.addItem(f"{plain}  \u00b7  {key}", key)
            self.instrument_combo.setItemData(
                self.instrument_combo.count() - 1, name,
                QtCore.Qt.ItemDataRole.ToolTipRole)
        # Sized for the ticker on the strip; the open list as wide as its names.
        self.instrument_combo.setSizeAdjustPolicy(
            QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.instrument_combo.setMinimumContentsLength(8)
        metrics = self.instrument_combo.fontMetrics()
        widest = max((metrics.horizontalAdvance(self.instrument_combo.itemText(i))
                      for i in range(self.instrument_combo.count())), default=0)
        self.instrument_combo.view().setMinimumWidth(widest + 48)
        # 40 instruments would make a popup taller than most screens.
        self.instrument_combo.setMaxVisibleItems(min(len(instruments), 24))
        # `activated` fires on a user choice only, so syncing the combo to
        # a typed command never loops back round as a second navigation.
        self.instrument_combo.activated.connect(
            lambda index: self.instrument_chosen.emit(
                self.instrument_combo.itemData(index)))
        row.addWidget(self.instrument_combo)

        for action in COMMODITY_ACTIONS:
            row.addWidget(self._button(action))
        for group in (FUND_ACTIONS, EQUITY_ACTIONS, CALENDAR_ACTIONS):
            row.addSpacing(6)
            row.addWidget(self._separator())
            for action in group:
                row.addWidget(self._button(action))

        row.addStretch(1)
        for action in TAIL_ACTIONS:
            row.addWidget(self._button(action))

    # -- construction -----------------------------------------------------
    def _button(self, action: NavAction) -> NavButton:
        button = NavButton(action)
        button.clicked.connect(lambda _checked=False, key=action.key:
                               self.triggered.emit(key))
        self.buttons[action.key] = button
        return button

    @staticmethod
    def _separator() -> QtWidgets.QFrame:
        line = QtWidgets.QFrame()
        line.setObjectName("navSep")
        line.setFixedSize(1, 20)
        return line

    @staticmethod
    def _group(text: str) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(text)
        label.setObjectName("navGroup")
        return label

    # -- state the window pushes in -----------------------------------------
    def set_active(self, key: str | None) -> None:
        """Light the button for the screen on show, and only that one."""
        if key in ANALYSIS_KEYS:
            key = ANALYSIS
        for name in SCREEN_KEYS:
            button = self.buttons.get(name)
            if button is not None:
                button.set_active(name == key)

    def set_instrument(self, key: str) -> None:
        index = self.instrument_combo.findData(key)
        if index >= 0 and index != self.instrument_combo.currentIndex():
            self.instrument_combo.setCurrentIndex(index)

    def set_symbol(self, symbol: str) -> None:
        button = self.buttons[EQ_DETAIL]
        button.set_label(symbol)
        button.setToolTip(f"{symbol} detail - chart, quote, profile and "
                          f"fundamentals   [F10]")

    def set_dock_visible(self, visible: bool) -> None:
        self.buttons[DOCK].set_active(visible)

    def set_refreshing(self, running: bool) -> None:
        """Lit while a refresh is in flight, but still clickable.

        Commodity and equity refreshes are independent - one running must
        not stop the other being started from its own screen.
        """
        self.buttons[REFRESH].set_active(running)
