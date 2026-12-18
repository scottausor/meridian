"""Palette and stylesheet for the desktop terminal.

The colours are carried over from the original PyQt terminal's
`ui/theme.py` so the desk still looks like the same desk - amber accent
on near-black, green/red for signed values.
"""

BACKGROUND = "#0b0d0f"
PANEL = "#101317"
RAISED = "#1a1e24"
BORDER = "#2a2e35"
TEXT = "#e8e8e0"
MUTED = "#8a8f98"
ACCENT = "#ff9f1c"
POSITIVE = "#3ddc84"
NEGATIVE = "#ff5c5c"
SECONDARY = "#4dd0e1"
BAND = "#2f4858"

MONO = "Consolas, 'Cascadia Mono', 'Courier New', monospace"

STYLESHEET = f"""
QMainWindow, QWidget {{
    background-color: {BACKGROUND};
    color: {TEXT};
    font-family: {MONO};
    font-size: 12px;
}}

QLabel#banner {{
    background-color: {PANEL};
    color: {MUTED};
    padding: 4px 10px;
    border-bottom: 1px solid {BORDER};
}}
QLabel#brand {{
    color: {ACCENT};
    font-size: 15px;
    font-weight: bold;
}}
QLabel#cmdLabel {{
    color: {ACCENT};
    font-weight: bold;
    padding: 0 8px;
}}
QLabel#screenTitle {{
    color: {ACCENT};
    font-size: 13px;
    font-weight: bold;
    padding: 6px 2px 2px 2px;
}}
QLabel#readout {{
    color: {ACCENT};
    padding: 2px 6px;
}}
QLabel#note {{
    color: {MUTED};
    padding: 4px 2px;
}}
QLabel#stale {{
    color: {NEGATIVE};
    padding: 4px 2px;
}}

QLineEdit {{
    background-color: {BACKGROUND};
    color: {TEXT};
    border: 1px solid {BORDER};
    padding: 6px 8px;
    selection-background-color: {ACCENT};
    selection-color: #1a1a1a;
}}
QLineEdit:focus {{
    border: 1px solid {ACCENT};
}}

QTableView {{
    background-color: {PANEL};
    alternate-background-color: #14181d;
    gridline-color: {BORDER};
    border: 1px solid {BORDER};
    color: {TEXT};
    selection-background-color: {RAISED};
    selection-color: {ACCENT};
}}
QHeaderView::section {{
    background-color: {RAISED};
    color: {ACCENT};
    padding: 5px 8px;
    border: none;
    border-bottom: 1px solid {BORDER};
    font-weight: bold;
}}
QTableView QTableCornerButton::section {{
    background-color: {RAISED};
    border: none;
}}

QTabWidget::pane {{
    border: 1px solid {BORDER};
    top: -1px;
}}
QTabBar::tab {{
    background: {PANEL};
    color: {MUTED};
    padding: 6px 16px;
    border: 1px solid {BORDER};
    border-bottom: none;
}}
QTabBar::tab:selected {{
    color: {ACCENT};
    background: {RAISED};
}}

QDockWidget {{
    color: {ACCENT};
    titlebar-close-icon: none;
    titlebar-normal-icon: none;
}}
QDockWidget::title {{
    background: {RAISED};
    padding: 5px 8px;
    border-bottom: 1px solid {BORDER};
}}

QStatusBar {{
    background-color: {PANEL};
    color: {MUTED};
    border-top: 1px solid {BORDER};
}}
QStatusBar::item {{ border: none; }}

QSplitter::handle {{ background-color: {BORDER}; }}
QSplitter::handle:horizontal {{ width: 2px; }}
QSplitter::handle:vertical {{ height: 2px; }}

QScrollBar:vertical {{
    background: {PANEL};
    width: 10px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: {BORDER};
    min-height: 24px;
}}
QScrollBar::handle:vertical:hover {{ background: {ACCENT}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QScrollBar:horizontal {{
    background: {PANEL};
    height: 10px;
    margin: 0;
}}
QScrollBar::handle:horizontal {{
    background: {BORDER};
    min-width: 24px;
}}
QScrollBar::handle:horizontal:hover {{ background: {ACCENT}; }}

QToolTip {{
    background-color: {RAISED};
    color: {TEXT};
    border: 1px solid {ACCENT};
}}
"""
