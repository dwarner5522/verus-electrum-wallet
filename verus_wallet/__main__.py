"""Entry point: python -m verus_wallet"""

import sys
from pathlib import Path

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from .gui import theme
from .gui.main_window import MainWindow
from .gui.setup_dialog import SetupDialog, UnlockDialog
from .storage import AppConfig


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Verus Electrum Wallet")
    app.setDesktopFileName("verus-electrum-wallet")  # matches the .desktop file, for the taskbar icon
    config = AppConfig.load()
    theme.load_fonts()
    theme.apply(app, config.theme)
    path = Path(config.wallet_path).expanduser()
    dialog = UnlockDialog(path) if path.exists() else SetupDialog(path)
    if dialog.exec() != dialog.DialogCode.Accepted or dialog.wallet is None:
        return 0
    window = MainWindow(config, dialog.wallet)
    hints = QGuiApplication.styleHints()
    if hasattr(hints, "colorSchemeChanged"):
        # Follow the desktop switching between light and dark, like the node app does.
        hints.colorSchemeChanged.connect(lambda _: config.theme == "system" and window.apply_theme())
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
