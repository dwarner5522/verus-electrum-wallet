"""Qt helpers: background tasks, QR rendering, small widgets."""

from __future__ import annotations

import traceback
from typing import Callable

import qrcode
from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPixmap
from PySide6.QtWidgets import QApplication, QInputDialog, QLineEdit, QMessageBox, QWidget

from ..electrum import ElectrumError
from ..rpc import RPCError
from ..wallet import WalletError

# User-facing failures that don't need a traceback on the console.
_EXPECTED = (WalletError, RPCError, ElectrumError, OSError, ConnectionError)


class _Signals(QObject):
    done = Signal(object)
    failed = Signal(str)


class _Task(QRunnable):
    def __init__(self, fn: Callable, signals: _Signals):
        super().__init__()
        self.fn = fn
        self.signals = signals

    def run(self):
        try:
            result = self.fn()
        except Exception as e:  # noqa: BLE001 - surfaced to the user
            if not isinstance(e, _EXPECTED):
                traceback.print_exc()
            self._emit(self.signals.failed, str(e) or e.__class__.__name__)
        else:
            self._emit(self.signals.done, result)

    @staticmethod
    def _emit(signal, value):
        try:
            signal.emit(value)
        except RuntimeError:
            pass  # the application is shutting down


_alive: set[_Signals] = set()


def run_task(fn: Callable, on_done: Callable | None = None, on_error: Callable | None = None) -> None:
    """Run fn() on the thread pool; callbacks are delivered on the GUI thread."""
    signals = _Signals()
    _alive.add(signals)  # keep the QObject alive until a callback fires

    def finish(cb, arg):
        _alive.discard(signals)
        if cb:
            cb(arg)

    signals.done.connect(lambda r: finish(on_done, r), Qt.QueuedConnection)
    signals.failed.connect(lambda m: finish(on_error, m), Qt.QueuedConnection)
    QThreadPool.globalInstance().start(_Task(fn, signals))


def qr_pixmap(data: str, size: int = 240) -> QPixmap:
    qr = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(data)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    n = len(matrix)
    img = QImage(n, n, QImage.Format_RGB32)
    black, white = QColor("black").rgb(), QColor("white").rgb()
    for y, row in enumerate(matrix):
        for x, cell in enumerate(row):
            img.setPixel(x, y, black if cell else white)
    return QPixmap.fromImage(img.scaled(size, size, Qt.KeepAspectRatio, Qt.FastTransformation))


def copy_to_clipboard(text: str) -> None:
    QGuiApplication.clipboard().setText(text)


def mono_font() -> QFont:
    f = QFont("monospace")
    f.setStyleHint(QFont.Monospace)
    return f


def error(parent: QWidget | None, message: str, title: str = "Error") -> None:
    QMessageBox.critical(parent, title, message)


def info(parent: QWidget | None, message: str, title: str = "Verus Wallet") -> None:
    QMessageBox.information(parent, title, message)


def confirm(parent: QWidget | None, message: str, title: str = "Confirm") -> bool:
    return QMessageBox.question(parent, title, message) == QMessageBox.Yes


def ask_password(parent: QWidget | None, prompt: str = "Enter wallet password:") -> str | None:
    pw, ok = QInputDialog.getText(parent, "Password", prompt, QLineEdit.Password)
    return pw if ok else None


def busy(on: bool) -> None:
    if on:
        QApplication.setOverrideCursor(Qt.WaitCursor)
    else:
        QApplication.restoreOverrideCursor()
