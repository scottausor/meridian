"""MERIDIAN, by WSI Resources: name, window and taskbar icon, banner logo.

The art lives in `assets/` - two SVG sources and the PNG/ICO files
rendered from them by `assets/make_icons.py`.

**Taskbar identity (Windows).** Meridian runs as `pythonw.exe`, like
Spyder and every other Python GUI. Without an identity of its own,
Windows files the window under Python's - generic icon, and grouped with
whatever else pythonw is running. `set_app_id()` gives the process its
own AppUserModelID, so it gets its own taskbar button with this icon. It
must run before the first window is created.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6 import QtCore, QtGui

ASSETS = Path(__file__).resolve().parent / "assets"
APP_NAME = "Meridian"
PUBLISHER = "WSI Resources"
VERSION = "1.0"
TAGLINE = "Commodity & markets terminal"
APP_ID = "WSIResources.Meridian"
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)
ICO_PATH = ASSETS / "meridian.ico"


def set_app_id(app_id: str = APP_ID) -> bool:
    """Give this process its own Windows taskbar identity. No-op elsewhere."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
        return True
    except Exception:
        return False


def app_icon() -> QtGui.QIcon:
    """Every rendered size, so Windows picks a sharp one for each place."""
    icon = QtGui.QIcon()
    for size in ICON_SIZES:
        path = ASSETS / f"meridian-{size}.png"
        if path.exists():
            icon.addFile(str(path), QtCore.QSize(size, size))
    return icon


def mark_pixmap(size: int, device_ratio: float = 1.0) -> QtGui.QPixmap:
    """The mark at `size` logical pixels, sharp on a high-DPI screen."""
    pixmap = app_icon().pixmap(QtCore.QSize(size, size), device_ratio)
    return pixmap
