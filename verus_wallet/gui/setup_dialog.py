"""First-run wallet creation / restore dialog and the unlock dialog."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QDialogButtonBox, QFormLayout,
                               QLabel, QLineEdit, QPlainTextEdit, QRadioButton, QStackedWidget,
                               QVBoxLayout, QWidget)

from ..crypto import decode_wif, encode_wif
from ..storage import WrongPassword
from ..wallet import Wallet, WalletError, legacy_seed_to_secret
from .theme import banner, primary, set_role
from .util import error, mono_font


class UnlockDialog(QDialog):
    def __init__(self, path: Path, parent=None):
        super().__init__(parent)
        self.path = path
        self.wallet: Wallet | None = None
        self.setWindowTitle("Unlock Verus Wallet")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(12)
        lay.addWidget(banner("Verus Wallet", "Enter your password to unlock"))
        lay.addWidget(set_role(QLabel(f"Wallet file: {path}"), "hint"))
        self.pw = QLineEdit(echoMode=QLineEdit.Password, placeholderText="Password")
        lay.addWidget(self.pw)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        primary(buttons.button(QDialogButtonBox.Ok)).setText("Unlock")
        buttons.accepted.connect(self._unlock)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def _unlock(self):
        try:
            self.wallet = Wallet.open(self.path, self.pw.text())
        except WrongPassword:
            error(self, "Incorrect password.")
            self.pw.selectAll()
            return
        except Exception as e:  # noqa: BLE001
            error(self, f"Could not open wallet: {e}")
            return
        self.accept()


class SetupDialog(QDialog):
    """Create a new seed, restore a seed, or import private keys."""

    def __init__(self, path: Path, parent=None):
        super().__init__(parent)
        self.path = path
        self.wallet: Wallet | None = None
        self.setWindowTitle("Create Verus Wallet")
        self.resize(620, 460)
        self.new_seed = Wallet.generate_mnemonic()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(12)
        lay.addWidget(banner("Verus Wallet", "Set up your Electrum light wallet"))
        self.stack = QStackedWidget()
        lay.addWidget(self.stack)

        # Page 0: choose
        p0 = QWidget()
        v = QVBoxLayout(p0)
        v.addWidget(QLabel("<h2>Welcome</h2>No wallet was found. What would you like to do?"))
        self.opt_new = QRadioButton("Create a new wallet (new 24-word seed)")
        self.opt_restore = QRadioButton("Restore a wallet from a BIP39 seed phrase")
        self.opt_import = QRadioButton("Import private keys (WIF) or a Verus Desktop / Verus Mobile seed")
        self.opt_new.setChecked(True)
        group = QButtonGroup(self)
        for b in (self.opt_new, self.opt_restore, self.opt_import):
            group.addButton(b)
            v.addWidget(b)
        v.addStretch()
        self.stack.addWidget(p0)

        # Page 1: show new seed
        p1 = QWidget()
        v = QVBoxLayout(p1)
        v.addWidget(QLabel("<h3>Your seed phrase</h3>Write these 24 words down on paper, in order, "
                           "and keep them somewhere safe. Anyone with them can spend your funds. "
                           "They are the only way to recover this wallet."))
        seed_box = QPlainTextEdit(self.new_seed, readOnly=True)
        seed_box.setFont(mono_font())
        v.addWidget(seed_box)
        self.seed_ack = QCheckBox("I have written down my seed phrase")
        v.addWidget(self.seed_ack)
        self.stack.addWidget(p1)

        # Page 2: restore seed
        p2 = QWidget()
        f = QFormLayout(p2)
        self.restore_words = QPlainTextEdit(placeholderText="word1 word2 ... (12, 15, 18, 21 or 24 words)")
        self.restore_pass = QLineEdit(placeholderText="Optional BIP39 passphrase (leave blank if unsure)")
        f.addRow(QLabel("<h3>Restore from seed</h3>"))
        f.addRow("Seed phrase:", self.restore_words)
        f.addRow("Passphrase:", self.restore_pass)
        self.stack.addWidget(p2)

        # Page 3: import keys
        p3 = QWidget()
        v = QVBoxLayout(p3)
        v.addWidget(QLabel("<h3>Import keys</h3>Enter one WIF private key per line (they start with "
                           "<b>U</b>), <b>or</b> the seed/passphrase from a Verus Desktop or Verus Mobile "
                           "\"lite\" wallet."))
        self.import_text = QPlainTextEdit()
        v.addWidget(self.import_text)
        self.import_legacy = QCheckBox("This is a Verus Desktop / Verus Mobile lite-mode seed, not WIF keys")
        v.addWidget(self.import_legacy)
        self.stack.addWidget(p3)

        # Page 4: password
        p4 = QWidget()
        f = QFormLayout(p4)
        f.addRow(QLabel("<h3>Set a password</h3>The wallet file is encrypted with this password."))
        self.pw1 = QLineEdit(echoMode=QLineEdit.Password)
        self.pw2 = QLineEdit(echoMode=QLineEdit.Password)
        f.addRow("Password:", self.pw1)
        f.addRow("Confirm:", self.pw2)
        self.stack.addWidget(p4)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.back_btn = self.buttons.addButton("Back", QDialogButtonBox.ActionRole)
        self.next_btn = primary(self.buttons.addButton("Next", QDialogButtonBox.AcceptRole))
        self.back_btn.clicked.connect(self._back)
        self.next_btn.clicked.connect(self._next)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)
        self._history: list[int] = []
        self._update_buttons()

    def _update_buttons(self):
        self.back_btn.setEnabled(bool(self._history))
        self.next_btn.setText("Create wallet" if self.stack.currentIndex() == 4 else "Next")

    def _go(self, idx: int):
        self._history.append(self.stack.currentIndex())
        self.stack.setCurrentIndex(idx)
        self._update_buttons()

    def _back(self):
        if self._history:
            self.stack.setCurrentIndex(self._history.pop())
            self._update_buttons()

    def _next(self):
        page = self.stack.currentIndex()
        if page == 0:
            self._go(1 if self.opt_new.isChecked() else 2 if self.opt_restore.isChecked() else 3)
        elif page == 1:
            if not self.seed_ack.isChecked():
                error(self, "Please confirm you have written down your seed phrase.")
                return
            self._go(4)
        elif page == 2:
            if not Wallet.check_mnemonic(self.restore_words.toPlainText()):
                error(self, "That is not a valid BIP39 seed phrase. Check the spelling and word order.")
                return
            self._go(4)
        elif page == 3:
            try:
                self._import_wifs()
            except ValueError as e:
                error(self, str(e))
                return
            self._go(4)
        elif page == 4:
            self._create()

    def _import_wifs(self) -> list[str]:
        text = self.import_text.toPlainText().strip()
        if not text:
            raise ValueError("Enter at least one key.")
        if self.import_legacy.isChecked():
            return [encode_wif(legacy_seed_to_secret(text))]
        wifs = [line.strip() for line in text.splitlines() if line.strip()]
        for w in wifs:
            try:
                decode_wif(w)
            except ValueError as e:
                raise ValueError(f"Invalid private key {w[:6]}…: {e}") from None
        return wifs

    def _create(self):
        if len(self.pw1.text()) < 8:
            error(self, "Use a password of at least 8 characters.")
            return
        if self.pw1.text() != self.pw2.text():
            error(self, "The passwords do not match.")
            return
        origin = self._history[1] if len(self._history) > 1 else 1
        try:
            if origin == 1:
                self.wallet = Wallet.create(self.path, self.pw1.text(), mnemonic=self.new_seed)
            elif origin == 2:
                self.wallet = Wallet.create(self.path, self.pw1.text(),
                                            mnemonic=self.restore_words.toPlainText(),
                                            passphrase=self.restore_pass.text())
            else:
                self.wallet = Wallet.create(self.path, self.pw1.text(), wifs=self._import_wifs())
        except (WalletError, ValueError) as e:
            error(self, str(e))
            return
        self.accept()
