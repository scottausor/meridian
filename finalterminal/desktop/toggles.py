"""A row of mutually exclusive buttons - one view of the same thing.

DAY uses it for an index's SUMMARY / MONTHLY / QUARTERLY / YEARLY view,
CRV for which board draws the curve. Options not available for the
instrument on screen are hidden rather than greyed, so TTF shows
SUMMARY | MONTHLY and gold shows nothing at all.
"""
from __future__ import annotations

from PySide6 import QtCore, QtWidgets

from .theme import ACCENT, MUTED

STYLE = f"""
QPushButton#toggle {{ background-color: #101317; color: {MUTED};
    border: 1px solid #2a2e35; padding: 4px 12px; font-size: 11px; }}
QPushButton#toggle:hover {{ border: 1px solid {ACCENT}; color: {ACCENT}; }}
QPushButton#toggle:checked {{ border: 1px solid {ACCENT}; color: {ACCENT};
    background-color: #1a1e24; }}"""


class ToggleBar(QtWidgets.QWidget):
    chosen = QtCore.Signal(str)

    def __init__(self, options, parent=None):
        """options: (code, text, tooltip) in display order."""
        super().__init__(parent)
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(2, 0, 2, 4)
        self.group = QtWidgets.QButtonGroup(self)
        self.buttons: dict[str, QtWidgets.QPushButton] = {}
        for code, text, tip in options:
            button = QtWidgets.QPushButton(text)
            button.setObjectName("toggle")
            button.setCheckable(True)
            button.setToolTip(tip)
            # Never take focus: typing carries on in the command bar.
            button.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
            button.clicked.connect(lambda _c=False, c=code: self.chosen.emit(c))
            self.group.addButton(button)
            self.buttons[code] = button
            row.addWidget(button)
        row.addStretch()
        self.setStyleSheet(STYLE)
        # A row of buttons: never more height than the buttons need.
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred,
                           QtWidgets.QSizePolicy.Policy.Fixed)

    def clear(self) -> None:
        """Nothing lit - the choice was made elsewhere (HIST's own dates)."""
        self.group.setExclusive(False)
        for button in self.buttons.values():
            button.setChecked(False)
        self.group.setExclusive(True)

    def show_options(self, codes, current: str) -> None:
        """Show only `codes`, with `current` lit; hide the bar for one or none."""
        codes = set(codes)
        for code, button in self.buttons.items():
            button.setVisible(code in codes)
        if current in self.buttons:
            self.buttons[current].setChecked(True)
        self.setVisible(len(codes) > 1)
