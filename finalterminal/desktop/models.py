"""Qt table models and item delegates.

Two models cover every screen: `FrameModel` for tabular data backed by a
DataFrame, and `MetricModel` for the label/value blocks beside the
charts. Formatting rules live in `Column` specs so a screen declares what
it wants rather than reimplementing signed colouring each time.
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
from PySide6 import QtCore, QtGui, QtWidgets

from .theme import ACCENT, BORDER, MUTED, NEGATIVE, POSITIVE, TEXT

ALIGN_RIGHT = (QtCore.Qt.AlignmentFlag.AlignRight
               | QtCore.Qt.AlignmentFlag.AlignVCenter)
ALIGN_LEFT = (QtCore.Qt.AlignmentFlag.AlignLeft
              | QtCore.Qt.AlignmentFlag.AlignVCenter)


@dataclass(frozen=True)
class Column:
    """How one column should be read out of a frame and drawn.

    kind:
      text    - plain string, dash when missing
      num     - formatted number, right aligned
      signed  - as num, green above zero and red below
      pct     - 0-100 percentile, drawn as a bar by PercentileDelegate
      bool    - yes/no, coloured
    """

    key: str
    header: str
    kind: str = "num"
    fmt: str = "{:,.2f}"
    width: int | None = None


def _is_missing(value) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


class FrameModel(QtCore.QAbstractTableModel):
    def __init__(self, columns: list[Column], frame: pd.DataFrame | None = None,
                 parent=None):
        super().__init__(parent)
        self.columns = columns
        self._frame = frame if frame is not None else pd.DataFrame()

    def set_frame(self, frame: pd.DataFrame) -> None:
        self.beginResetModel()
        self._frame = frame if frame is not None else pd.DataFrame()
        self.endResetModel()

    def rowCount(self, parent=QtCore.QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._frame)

    def columnCount(self, parent=QtCore.QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.columns)

    def column_spec(self, index: int) -> Column:
        return self.columns[index]

    def headerData(self, section, orientation, role=QtCore.Qt.ItemDataRole.DisplayRole):
        if role != QtCore.Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == QtCore.Qt.Orientation.Horizontal:
            return self.columns[section].header
        return str(section + 1)

    def raw_value(self, row: int, column: int):
        spec = self.columns[column]
        if spec.key not in self._frame.columns:
            return None
        return self._frame.iloc[row][spec.key]

    def data(self, index, role=QtCore.Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        spec = self.columns[index.column()]
        value = self.raw_value(index.row(), index.column())

        if role == QtCore.Qt.ItemDataRole.DisplayRole:
            if _is_missing(value):
                return "--"
            if spec.kind == "text":
                return str(value)
            if spec.kind == "bool":
                return "yes" if value else "no"
            if spec.kind == "pct":
                return ""              # drawn by the delegate
            try:
                return spec.fmt.format(value)
            except (ValueError, TypeError):
                return str(value)

        if role == QtCore.Qt.ItemDataRole.TextAlignmentRole:
            return ALIGN_LEFT if spec.kind in ("text", "pct") else ALIGN_RIGHT

        if role == QtCore.Qt.ItemDataRole.ForegroundRole:
            if _is_missing(value):
                return QtGui.QColor(MUTED)
            if spec.kind == "signed":
                if value > 0:
                    return QtGui.QColor(POSITIVE)
                if value < 0:
                    return QtGui.QColor(NEGATIVE)
                return QtGui.QColor(MUTED)
            if spec.kind == "bool":
                return QtGui.QColor(POSITIVE if value else MUTED)
            if spec.kind == "text" and index.column() == 0:
                return QtGui.QColor(ACCENT)
            return QtGui.QColor(TEXT)

        if role == QtCore.Qt.ItemDataRole.UserRole:
            return value
        return None


class PercentileDelegate(QtWidgets.QStyledItemDelegate):
    """Draws a 0-100 percentile as an inline bar plus its value.

    Colour follows the reading, not the column: cheap at the bottom of
    the range is green, expensive at the top is red.
    """

    def paint(self, painter, option, index):
        value = index.data(QtCore.Qt.ItemDataRole.UserRole)
        if _is_missing(value):
            super().paint(painter, option, index)
            painter.save()
            painter.setPen(QtGui.QColor(MUTED))
            painter.drawText(option.rect.adjusted(4, 0, -4, 0),
                             int(ALIGN_LEFT), "--")
            painter.restore()
            return

        painter.save()
        if option.state & QtWidgets.QStyle.StateFlag.State_Selected:
            painter.fillRect(option.rect, option.palette.highlight())

        rect = option.rect.adjusted(4, 4, -4, -4)
        text_width = 44
        bar_area = QtCore.QRect(rect.left(), rect.top(),
                                max(rect.width() - text_width, 10), rect.height())

        pct = max(0.0, min(100.0, float(value)))
        colour = QtGui.QColor(NEGATIVE if pct >= 80
                              else POSITIVE if pct <= 20 else ACCENT)

        painter.setPen(QtGui.QPen(QtGui.QColor(BORDER)))
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        painter.drawRect(bar_area)

        filled = QtCore.QRect(bar_area)
        filled.setWidth(int(bar_area.width() * pct / 100.0))
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(colour)
        painter.drawRect(filled)

        painter.setPen(colour)
        painter.drawText(QtCore.QRect(bar_area.right() + 6, rect.top(),
                                      text_width - 6, rect.height()),
                         int(ALIGN_RIGHT), f"{pct:.1f}")
        painter.restore()


@dataclass(frozen=True)
class Metric:
    label: str
    value: str
    colour: str = TEXT
    is_header: bool = False


class MetricModel(QtCore.QAbstractTableModel):
    """Two-column label/value block, used beside the charts."""

    def __init__(self, metrics: list[Metric] | None = None, parent=None):
        super().__init__(parent)
        self._metrics = metrics or []

    def set_metrics(self, metrics: list[Metric]) -> None:
        self.beginResetModel()
        self._metrics = metrics
        self.endResetModel()

    def rowCount(self, parent=QtCore.QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._metrics)

    def columnCount(self, parent=QtCore.QModelIndex()) -> int:
        return 0 if parent.isValid() else 2

    def headerData(self, section, orientation, role=QtCore.Qt.ItemDataRole.DisplayRole):
        return None

    def data(self, index, role=QtCore.Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        metric = self._metrics[index.row()]

        if role == QtCore.Qt.ItemDataRole.DisplayRole:
            return metric.label if index.column() == 0 else metric.value

        if role == QtCore.Qt.ItemDataRole.TextAlignmentRole:
            return ALIGN_LEFT if index.column() == 0 else ALIGN_RIGHT

        if role == QtCore.Qt.ItemDataRole.ForegroundRole:
            if metric.is_header:
                return QtGui.QColor(ACCENT)
            return QtGui.QColor(MUTED if index.column() == 0 else metric.colour)

        if role == QtCore.Qt.ItemDataRole.FontRole and metric.is_header:
            font = QtGui.QFont()
            font.setBold(True)
            return font
        return None


def make_table(model, delegate_columns: dict[int, QtWidgets.QStyledItemDelegate] | None = None,
               stretch_column: int | None = None) -> QtWidgets.QTableView:
    """A read-only table wired up the way every screen wants it."""
    table = QtWidgets.QTableView()
    table.setModel(model)
    table.setAlternatingRowColors(True)
    table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(
        QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(
        QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
    table.verticalHeader().setVisible(False)
    table.setShowGrid(False)
    table.setWordWrap(False)

    header = table.horizontalHeader()
    header.setSectionResizeMode(
        QtWidgets.QHeaderView.ResizeMode.ResizeToContents)

    # Columns that declare an explicit width need Fixed mode - under
    # ResizeToContents a setColumnWidth call is silently ignored, which
    # is what squashed the percentile bars down to a few pixels.
    for index, spec in enumerate(getattr(model, "columns", [])):
        if spec.width:
            header.setSectionResizeMode(
                index, QtWidgets.QHeaderView.ResizeMode.Fixed)
            table.setColumnWidth(index, spec.width)

    if stretch_column is not None:
        header.setSectionResizeMode(
            stretch_column, QtWidgets.QHeaderView.ResizeMode.Stretch)
    else:
        header.setStretchLastSection(True)

    for column, delegate in (delegate_columns or {}).items():
        delegate.setParent(table)
        table.setItemDelegateForColumn(column, delegate)

    table.verticalHeader().setDefaultSectionSize(22)
    return table
