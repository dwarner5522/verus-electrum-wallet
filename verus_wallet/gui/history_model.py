"""Table model for transaction history.

A model/view table only builds the rows that are on screen, so wallets with tens of
thousands of transactions stay responsive (a QTableWidget creates every cell up front).
"""

from __future__ import annotations

import datetime
from typing import Callable

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QColor

from ..wallet import HistoryItem, fmt_amount
from . import theme

FULL_COLUMNS = ["Date", "Status", "Label / Address", "Amount (VRSC)", "Fee", "Transaction ID"]
SHORT_COLUMNS = FULL_COLUMNS[:4]
AMOUNT_COL, FEE_COL = 3, 4


def ts_text(ts: int | None) -> str:
    if not ts:
        return "pending"
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def status_text(h: HistoryItem) -> str:
    if h.height <= 0:
        return "unconfirmed"
    return f"{h.confirmations:,} conf" if h.confirmations < 100 else "confirmed"


class HistoryModel(QAbstractTableModel):
    def __init__(self, label_for: Callable[[str], str], full: bool, parent=None):
        super().__init__(parent)
        self._label_for = label_for
        self._columns = FULL_COLUMNS if full else SHORT_COLUMNS
        self._items: list[HistoryItem] = []
        self._num_font = theme.numeric_font()

    def set_items(self, items: list[HistoryItem]) -> None:
        same_rows = [(h.txid, h.height) for h in items] == [(h.txid, h.height) for h in self._items]
        self._items = list(items)
        if same_rows:
            # Only confirmations/labels can have changed: repaint in place, keeping scroll and selection.
            if items:
                self.dataChanged.emit(self.index(0, 0), self.index(len(items) - 1, len(self._columns) - 1))
        else:
            self.beginResetModel()
            self.endResetModel()

    def refresh_labels(self) -> None:
        if self._items:
            self.dataChanged.emit(self.index(0, 2), self.index(len(self._items) - 1, 2))

    def item_at(self, row: int) -> HistoryItem | None:
        return self._items[row] if 0 <= row < len(self._items) else None

    # ------------------------------------------------------------------ Qt model API
    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._items)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._columns)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation != Qt.Horizontal:
            return None
        if role == Qt.DisplayRole:
            return self._columns[section]
        if role == Qt.TextAlignmentRole:
            return int((Qt.AlignRight if section in (AMOUNT_COL, FEE_COL) else Qt.AlignLeft) | Qt.AlignVCenter)
        return None

    def data(self, index: QModelIndex, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        h = self._items[index.row()]
        col = index.column()
        if role == Qt.DisplayRole:
            if col == 0:
                return ts_text(h.timestamp)
            if col == 1:
                return status_text(h)
            if col == 2:
                return self._label_for(h.txid) or h.counterparty
            if col == AMOUNT_COL:
                return fmt_amount(h.delta, signed=True)
            if col == FEE_COL:
                return fmt_amount(h.fee) if (h.fee is not None and h.delta < 0) else ""
            return h.txid
        if role == Qt.TextAlignmentRole and col in (AMOUNT_COL, FEE_COL):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.ForegroundRole:
            p = theme.current()
            if col == AMOUNT_COL:
                return QColor(p.good if h.delta > 0 else p.bad if h.delta < 0 else p.muted)
            if col == 1 and h.height <= 0:
                return QColor(p.warn)
            if col in (0, 1, FEE_COL, 5):
                return QColor(p.muted)
        if role == Qt.FontRole and col in (AMOUNT_COL, FEE_COL):
            return self._num_font
        if role == Qt.UserRole:
            return h
        return None
