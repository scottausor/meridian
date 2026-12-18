"""Regenerate the MERIDIAN icon files from the two SVG sources.

    python finalterminal/desktop/assets/make_icons.py

Writes meridian-<size>.png for each size in SIZES - the small SVG up to
32 px, the full one above - and meridian.ico holding all of them, for a
Windows shortcut. Only needs PySide6.
"""
from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtGui, QtSvg  # noqa: E402

HERE = Path(__file__).resolve().parent
SIZES = (16, 24, 32, 48, 64, 128, 256)
SMALL_UP_TO = 32


def render(svg: Path, size: int) -> QtGui.QImage:
    renderer = QtSvg.QSvgRenderer(str(svg))
    image = QtGui.QImage(size, size, QtGui.QImage.Format.Format_ARGB32)
    image.fill(QtCore.Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(image)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    renderer.render(painter)
    painter.end()
    return image


def png_bytes(image: QtGui.QImage) -> bytes:
    buffer = QtCore.QBuffer()
    buffer.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(buffer.data())


def write_ico(path: Path, images: dict[int, bytes]) -> None:
    """A multi-size .ico with PNG-compressed entries (Windows Vista on)."""
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = len(header) + 16 * len(images)
    entries, blobs = b"", b""
    for size, data in sorted(images.items()):
        dim = 0 if size >= 256 else size          # 0 means 256 in the format
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        blobs += data
        offset += len(data)
    path.write_bytes(header + entries + blobs)


def main() -> int:
    images = {}
    for size in SIZES:
        source = HERE / ("meridian-small.svg" if size <= SMALL_UP_TO else "meridian.svg")
        data = png_bytes(render(source, size))
        (HERE / f"meridian-{size}.png").write_bytes(data)
        images[size] = data
    write_ico(HERE / "meridian.ico", images)
    print(f"wrote {len(SIZES)} PNGs and meridian.ico to {HERE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
