"""Main wallet window."""

from __future__ import annotations

import datetime
from decimal import Decimal, InvalidOperation

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
                               QInputDialog, QLabel, QLineEdit, QMainWindow, QMenu, QPlainTextEdit,
                               QPushButton, QScrollArea, QSizePolicy, QSpinBox, QStackedWidget, QTabBar, QTableView,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .. import __version__
from .. import constants as C
from ..crypto import is_sapling_address, is_transparent_address
from ..electrum import ElectrumClient
from ..rpc import FallbackRPC, RPCError, VerusRPC, make_rpc, memo_from_hex, memo_to_hex
from ..storage import AppConfig, RPCConfig
from ..wallet import HistoryItem, Wallet, WalletError, WalletState, fmt_amount, parse_amount
from . import theme
from .history_model import HistoryModel, status_text
from .theme import Stat, card, primary, set_role
from .util import (ask_password, confirm, copy_to_clipboard, error, info, mono_font, qr_pixmap,
                   run_task)

Z_FEE = Decimal("0.0001")
TABS = ["Overview", "History", "Send", "Receive", "Private", "Settings"]


def _ts(ts: int | None) -> str:
    if not ts:
        return "pending"
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _dec(d) -> str:
    """Display form with thousands separators; use f"{d:.8f}" for values put back into input fields."""
    return f"{Decimal(str(d)):,.8f}"


def _page(scroll: bool = False) -> tuple[QWidget, QVBoxLayout]:
    """A tab page on the light page background; scrollable for tall forms."""
    inner = QWidget(objectName="page")
    v = QVBoxLayout(inner)
    v.setContentsMargins(24, 20, 24, 20)
    v.setSpacing(16)
    if not scroll:
        return inner, v
    area = QScrollArea(objectName="page")
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.NoFrame)
    area.setWidget(inner)
    return area, v


def _form() -> QFormLayout:
    f = QFormLayout()
    f.setHorizontalSpacing(18)
    f.setVerticalSpacing(10)
    f.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    return f


def _compact(button: QPushButton) -> QPushButton:
    """Keep a button at its natural width inside a form instead of stretching across the row."""
    button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    return button


def _item(text: str, align_right: bool = False, data=None) -> QTableWidgetItem:
    it = QTableWidgetItem(text)
    it.setFlags(it.flags() & ~Qt.ItemIsEditable)
    if align_right:
        it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
    if data is not None:
        it.setData(Qt.UserRole, data)
    return it


def _tx_view(model: HistoryModel, full: bool) -> QTableView:
    """Transaction table. Fixed column widths: sizing columns to their contents would
    measure every row, which freezes the window on wallets with thousands of transactions."""
    t = QTableView()
    t.setModel(model)
    t.setShowGrid(False)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(34)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setContextMenuPolicy(Qt.CustomContextMenu)
    t.setWordWrap(False)
    header = t.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.Interactive)
    widths = [150, 110, 0, 160, 110, 0] if full else [150, 110, 0, 170]
    for col, width in enumerate(widths):
        if width:
            t.setColumnWidth(col, width)
    header.setSectionResizeMode(2, QHeaderView.Stretch)
    if full:
        t.setColumnWidth(5, 280)
        t.setTextElideMode(Qt.ElideMiddle)  # long txids and addresses keep both ends visible
    return t


def _table(headers: list[str], stretch: int) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setShowGrid(False)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(34)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    t.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.Stretch)
    t.setContextMenuPolicy(Qt.CustomContextMenu)
    return t


class MainWindow(QMainWindow):
    def __init__(self, config: AppConfig, wallet: Wallet):
        super().__init__()
        self.config = config
        self.wallet = wallet
        self.client: ElectrumClient | None = None
        self.rpc: VerusRPC | None = None
        self._syncing = False
        self._private_syncing = False
        self.private: dict = {}
        self._make_backends()

        self.setWindowTitle(f"Verus Electrum Wallet {__version__} — {wallet.path.name}")
        self.resize(1140, 800)
        self.setMinimumSize(900, 640)
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_masthead())
        self.stack = QStackedWidget()
        for page in (self._build_overview(), self._build_history(), self._build_send(),
                     self._build_receive(), self._build_private(), self._build_settings()):
            self.stack.addWidget(page)
        self.nav.currentChanged.connect(self.stack.setCurrentIndex)
        root.addWidget(self.stack, 1)
        self.setCentralWidget(central)
        self._build_menu()

        self.net_label = QLabel("Connecting…")
        self.rpc_label = QLabel("")
        self.statusBar().addWidget(self.net_label, 1)
        self.statusBar().addPermanentWidget(self.rpc_label)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(max(10, self.config.refresh_seconds) * 1000)
        self._show_receive_address()
        QTimer.singleShot(0, self.refresh)

    # ================================================================== backends
    def _make_backends(self):
        if self.client:
            self.client.close()
        e = self.config.electrum
        self.client = ElectrumClient(e.host, e.port, e.use_ssl, e.verify_ssl)
        self.rpc = make_rpc(self.config.rpc)

    def refresh(self):
        if not self._syncing:
            self._syncing = True
            client, rpc = self.client, self.rpc
            run_task(lambda: self.wallet.sync(client, rpc), self._on_synced, self._on_sync_error)
        if self.rpc and not self._private_syncing:
            self._private_syncing = True
            rpc = self.rpc
            run_task(lambda: self._fetch_private(rpc), self._on_private, self._on_private_error)
        elif not self.rpc:
            self.rpc_label.setText("Private: verusd RPC not configured")
            self.priv_status.setText("verusd RPC is not configured. Set it up in the Settings tab to use "
                                     "private z-addresses.")

    def _on_synced(self, state: WalletState):
        self._syncing = False
        e = self.config.electrum
        self.net_label.setText(f"Connected to {e.host}:{e.port} ({self.client.server_version}) · "
                               f"block {state.tip_height:,}")
        self.pill.setText(theme.pill_html("Synced", "ok"))
        self.pill.setToolTip(self.net_label.text())
        self._render_state(state)

    def _on_sync_error(self, msg: str):
        self._syncing = False
        e = self.config.electrum
        self.net_label.setText(f"⚠ Not connected to {e.host}:{e.port}: {msg}")
        self.pill.setText(theme.pill_html("Offline", "error"))
        self.pill.setToolTip(self.net_label.text())

    # ================================================================== masthead
    def _build_masthead(self) -> QFrame:
        """Blue header like the Verus Node app: logo, name, status pill, total balance, navigation."""
        m = QFrame(objectName="masthead")
        v = QVBoxLayout(m)
        v.setContentsMargins(28, 20, 28, 14)
        v.setSpacing(0)

        top = QHBoxLayout()
        top.setSpacing(14)
        logo = QLabel()
        logo.setPixmap(theme.svg_pixmap("verus-icon-white.svg", 44))
        top.addWidget(logo)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(QLabel("Verus Wallet", objectName="mastTitle"))
        titles.addWidget(QLabel(f"Electrum light wallet · {self.wallet.path.stem}", objectName="mastSub"))
        top.addLayout(titles, 1)
        self.pill = QLabel(theme.pill_html("Connecting", "busy"), objectName="pill")
        top.addWidget(self.pill)
        v.addLayout(top)

        v.addSpacing(22)
        v.addWidget(QLabel("Total balance", objectName="heroLabel"))
        self.hero_total = QLabel(theme.hero_amount_html("–", C.TICKER), objectName="heroValue")
        self.hero_total.setFont(theme.numeric_font())
        self.hero_total.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.hero_total)
        self.hero_detail = QLabel("", objectName="heroDetail")
        self.hero_detail.setFont(theme.numeric_font())
        v.addWidget(self.hero_detail)

        v.addSpacing(18)
        self.nav = QTabBar(objectName="nav")
        self.nav.setDrawBase(False)
        self.nav.setExpanding(False)
        self.nav.setCursor(Qt.PointingHandCursor)
        for name in TABS:
            self.nav.addTab(name)
        v.addWidget(self.nav)
        return m

    # ================================================================== menu
    def _build_menu(self):
        m = self.menuBar().addMenu("&Wallet")
        for text, slot in (("Refresh", self.refresh),
                           ("Show seed phrase…", self._show_seed),
                           ("Import private key…", self._import_key),
                           ("Change password…", self._change_password)):
            act = QAction(text, self)
            act.triggered.connect(slot)
            m.addAction(act)
        m.addSeparator()
        quit_act = QAction("Quit", self)
        quit_act.triggered.connect(self.close)
        m.addAction(quit_act)

    def _require_password(self) -> bool:
        pw = ask_password(self)
        if pw is None:
            return False
        if not self.wallet.check_password(pw):
            error(self, "Incorrect password.")
            return False
        return True

    def _show_seed(self):
        if not self.wallet.has_seed:
            info(self, "This wallet was created from imported private keys and has no seed phrase.")
            return
        if self._require_password():
            dlg = QDialog(self)
            dlg.setWindowTitle("Seed phrase")
            v = QVBoxLayout(dlg)
            v.addWidget(QLabel("Never share these words. Anyone who has them can spend your funds."))
            box = QPlainTextEdit(self.wallet.mnemonic, readOnly=True)
            box.setFont(mono_font())
            v.addWidget(box)
            if self.wallet.data.get("passphrase"):
                v.addWidget(QLabel("This wallet also uses a BIP39 passphrase (not shown)."))
            dlg.resize(520, 220)
            dlg.exec()

    def _import_key(self):
        text, ok = QInputDialog.getText(self, "Import",
                                        "WIF private key (U…), or a Verus Desktop/Mobile lite seed:",
                                        QLineEdit.Password)
        if not ok or not text.strip():
            return
        try:
            if text.strip().startswith("U") and len(text.strip()) in (51, 52):
                key = self.wallet.import_wif(text.strip())
            else:
                key = self.wallet.import_legacy_seed(text.strip())
        except (WalletError, ValueError) as e:
            error(self, str(e))
            return
        info(self, f"Imported {key.address}. Its balance and history will appear after the next refresh.")
        self._render_addresses()
        self.refresh()

    def _change_password(self):
        old = ask_password(self, "Current password:")
        if old is None:
            return
        new = ask_password(self, "New password (8+ characters):")
        if new is None:
            return
        if len(new) < 8 or ask_password(self, "Confirm new password:") != new:
            error(self, "Passwords must match and be at least 8 characters.")
            return
        try:
            self.wallet.change_password(old, new)
        except WalletError as e:
            error(self, str(e))
            return
        info(self, "Password changed.")

    # ================================================================== overview
    def _build_overview(self) -> QWidget:
        w, v = _page()
        stats = QGridLayout()
        stats.setSpacing(12)
        self.st_confirmed = Stat("Transparent · confirmed", C.TICKER)
        self.st_unconfirmed = Stat("Transparent · unconfirmed", C.TICKER)
        self.st_private = Stat("Private (z) · on your node", C.TICKER)
        self.st_height = Stat("Latest block", "Verus mainnet")
        for col, s in enumerate((self.st_confirmed, self.st_unconfirmed, self.st_private, self.st_height)):
            stats.addWidget(s, 0, col)
        v.addLayout(stats)
        box, bv = card("Recent transactions", "Double-click a transaction for details.")
        self.ov_model = HistoryModel(self.wallet.label, full=False, parent=self)
        self.ov_table = _tx_view(self.ov_model, full=False)
        self.ov_table.doubleClicked.connect(lambda idx: self._tx_details(self.ov_model.item_at(idx.row())))
        bv.addWidget(self.ov_table)
        v.addWidget(box, 1)
        return w

    def _update_totals(self):
        s = self.wallet.state
        priv = self.private.get("private", Decimal(0))
        total = Decimal(s.confirmed + s.unconfirmed) / C.COIN + priv
        self.hero_total.setText(theme.hero_amount_html(_dec(total), C.TICKER))
        parts = [f"{fmt_amount(s.confirmed + s.unconfirmed)} transparent"]
        parts.append(f"{_dec(priv)} private" if self.private else "private: node not connected")
        self.hero_detail.setText("  ·  ".join(parts))
        self.st_confirmed.set(fmt_amount(s.confirmed))
        self.st_unconfirmed.set(fmt_amount(s.unconfirmed))
        self.st_private.set(_dec(priv) if self.private else "–", C.TICKER if self.private else "verusd not connected")
        if s.tip_height:
            self.st_height.set(f"{s.tip_height:,}")

    # ================================================================== history
    def _build_history(self) -> QWidget:
        w, v = _page()
        box, bv = card("Transaction history")
        self.hist_summary = set_role(QLabel(""), "hint")
        self.hist_summary.setWordWrap(True)
        bv.addWidget(self.hist_summary)
        self.hist_notice = set_role(QLabel(""), "notice")
        self.hist_notice.setWordWrap(True)
        self.hist_notice.hide()
        bv.addWidget(self.hist_notice)
        self.hist_model = HistoryModel(self.wallet.label, full=True, parent=self)
        self.hist_table = _tx_view(self.hist_model, full=True)
        self.hist_table.doubleClicked.connect(lambda idx: self._tx_details(self.hist_model.item_at(idx.row())))
        self.hist_table.customContextMenuRequested.connect(self._history_menu)
        bv.addWidget(self.hist_table)
        v.addWidget(box, 1)
        return w

    def _history_menu(self, pos):
        h = self.hist_model.item_at(self.hist_table.rowAt(pos.y()))
        if h is None:
            return
        menu = QMenu(self)
        menu.addAction("Details…", lambda: self._tx_details(h))
        menu.addAction("Copy transaction ID", lambda: copy_to_clipboard(h.txid))
        menu.addAction("Edit label…", lambda: self._edit_label(h.txid))
        menu.exec(self.hist_table.viewport().mapToGlobal(pos))

    def _edit_label(self, txid: str):
        text, ok = QInputDialog.getText(self, "Label", "Label for this transaction:",
                                        text=self.wallet.label(txid))
        if ok:
            self.wallet.set_label(txid, text.strip())
            self._refresh_labels()

    def _refresh_labels(self):
        self.hist_model.refresh_labels()
        self.ov_model.refresh_labels()

    def _tx_details(self, h: HistoryItem | None):
        if h is None:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Transaction")
        outer = QVBoxLayout(dlg)
        outer.setContentsMargins(18, 18, 18, 18)
        outer.setSpacing(14)
        kind = "Received" if h.delta > 0 else "Sent" if h.delta < 0 else "Moved between your addresses"
        outer.addWidget(theme.banner(f"{fmt_amount(h.delta, signed=True)} {C.TICKER}", kind))
        f = _form()
        outer.addLayout(f)
        txid = QLineEdit(h.txid, readOnly=True)
        txid.setFont(mono_font())
        txid.setMinimumWidth(560)
        f.addRow("Transaction ID", txid)
        f.addRow("Status", QLabel(status_text(h) + (f" (block {h.height:,})" if h.height > 0 else "")))
        f.addRow("Date", QLabel(_ts(h.timestamp)))
        if h.fee is not None and h.delta < 0:
            f.addRow("Fee", QLabel(f"{fmt_amount(h.fee)} {C.TICKER}"))
        party = QLabel(h.counterparty)
        party.setTextInteractionFlags(Qt.TextSelectableByMouse)
        f.addRow("To" if h.delta < 0 else "Received on", party)
        label = QLineEdit(self.wallet.label(h.txid))
        f.addRow("Label", label)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Close)
        primary(buttons.button(QDialogButtonBox.Save))
        copy_btn = buttons.addButton("Copy ID", QDialogButtonBox.ActionRole)
        copy_btn.clicked.connect(lambda: copy_to_clipboard(h.txid))
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        outer.addWidget(buttons)
        if dlg.exec() == QDialog.Accepted:
            self.wallet.set_label(h.txid, label.text().strip())
            self._refresh_labels()

    # ================================================================== send
    def _build_send(self) -> QWidget:
        w, v = _page()
        box, bv = card("Send VRSC", "Pay from your transparent wallet. The transaction is signed on this "
                                    "computer and broadcast through your Electrum server.")
        f = _form()
        bv.addLayout(f)
        self.send_to = QLineEdit(placeholderText="R… address")
        self.send_to.setFont(mono_font())
        amt_row = QHBoxLayout()
        self.send_amount = QLineEdit(placeholderText="0.00000000")
        self.send_max = QCheckBox("Send entire balance")
        self.send_max.toggled.connect(lambda on: self.send_amount.setEnabled(not on))
        amt_row.addWidget(self.send_amount)
        amt_row.addWidget(self.send_max)
        self.send_avail = set_role(QLabel(""), "hint")
        f.addRow("Pay to", self.send_to)
        f.addRow("Amount", amt_row)
        f.addRow("", self.send_avail)
        f.addRow("Fee", set_role(QLabel(f"Automatic: {fmt_amount(C.MIN_RELAY_FEE)} VRSC minimum, "
                                        f"{fmt_amount(C.FEE_PER_KB)} per kB"), "muted"))
        btns = QHBoxLayout()
        send_btn = primary(QPushButton("Review and send"))
        send_btn.clicked.connect(self._send_clicked)
        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(self._clear_send)
        btns.addStretch()
        btns.addWidget(clear_btn)
        btns.addWidget(send_btn)
        bv.addSpacing(4)
        bv.addLayout(btns)
        v.addWidget(box)
        tip = set_role(QLabel("To send to a private <b>zs…</b> address, or to send privately, use the "
                              "<b>Private</b> tab."), "hint")
        v.addWidget(tip)
        v.addStretch()
        return w

    def _clear_send(self):
        self.send_to.clear()
        self.send_amount.clear()
        self.send_max.setChecked(False)

    def _send_clicked(self):
        dest = self.send_to.text().strip()
        if is_sapling_address(dest):
            error(self, "That is a private zs-address. Shielding requires the full node; use the "
                        "Private (z) tab: Deposit, then Shield.")
            return
        if not is_transparent_address(dest):
            error(self, "Enter a valid Verus R-address.")
            return
        send_max = self.send_max.isChecked()
        try:
            amount = 0 if send_max else parse_amount(self.send_amount.text())
        except WalletError as e:
            error(self, str(e))
            return
        self._send_transparent(dest, amount, send_max, on_sent=self._clear_send)

    def _send_transparent(self, dest: str, amount: int, send_max: bool, on_sent=None):
        def built(result):
            tx, fee = result
            sent = tx.outputs[0].value
            msg = (f"Send <b>{fmt_amount(sent)} VRSC</b><br>to <tt>{dest}</tt><br><br>"
                   f"Network fee: {fmt_amount(fee)} VRSC<br>Total: <b>{fmt_amount(sent + fee)} VRSC</b>")
            if not confirm(self, msg, "Confirm payment") or not self._require_password():
                return
            client = self.client
            run_task(lambda: self.wallet.broadcast(client, tx), sent_ok,
                     lambda m: error(self, m, "Broadcast failed"))

        def sent_ok(txid):
            if on_sent:
                on_sent()
            info(self, f"Transaction sent.\n\nTransaction ID:\n{txid}")
            self.refresh()

        run_task(lambda: self.wallet.build_transaction(dest, amount, send_max=send_max), built,
                 lambda m: error(self, m, "Cannot create transaction"))

    # ================================================================== receive
    def _build_receive(self) -> QWidget:
        w, v = _page()
        top = QHBoxLayout()
        top.setSpacing(16)
        box, left = card("Your receiving address",
                         "Share this address or QR code to receive VRSC. A fresh address is shown once the "
                         "current one has received funds.")
        self.recv_addr = QLineEdit(readOnly=True)
        self.recv_addr.setFont(mono_font())
        left.addWidget(self.recv_addr)
        row = QHBoxLayout()
        copy_btn = primary(QPushButton("Copy address"))
        copy_btn.clicked.connect(lambda: copy_to_clipboard(self.recv_addr.text()))
        new_btn = QPushButton("New address")
        new_btn.clicked.connect(self._new_receive_address)
        new_btn.setEnabled(self.wallet.has_seed)
        row.addWidget(copy_btn)
        row.addWidget(new_btn)
        row.addStretch()
        left.addLayout(row)
        left.addStretch()
        top.addWidget(box, 1)
        qr_card = QFrame(objectName="qrcard")
        qv = QVBoxLayout(qr_card)
        qv.setContentsMargins(14, 14, 14, 14)
        self.recv_qr = QLabel()
        self.recv_qr.setFixedSize(200, 200)
        qv.addWidget(self.recv_qr)
        top.addWidget(qr_card)
        v.addLayout(top)
        abox, av = card("All addresses", "Right-click an address to copy it, show its QR code or export its key.")
        self.addr_table = _table(["Type", "Address", "Balance (VRSC)", "Used", "Derivation"], 1)
        self.addr_table.customContextMenuRequested.connect(self._address_menu)
        av.addWidget(self.addr_table)
        v.addWidget(abox, 1)
        return w

    def _show_receive_address(self, address: str | None = None):
        addr = address or self.wallet.receive_address()
        self.recv_addr.setText(addr)
        self.recv_qr.setPixmap(qr_pixmap(addr, 200))
        self._render_addresses()

    def _new_receive_address(self):
        try:
            self._show_receive_address(self.wallet.new_receive_address())
        except WalletError as e:
            error(self, str(e))

    def _render_addresses(self):
        bal: dict[str, int] = {}
        for u in self.wallet.state.utxos:
            bal[u.key.address] = bal.get(u.key.address, 0) + u.value
        used = set(self.wallet.data["used"])
        keys = self.wallet.all_keys()
        self.addr_table.setRowCount(len(keys))
        for r, k in enumerate(keys):
            kind = "imported" if k.path == "imported" else ("change" if k.is_change else "receive")
            addr_item = _item(k.address, data=k.address)
            addr_item.setFont(mono_font())
            for c, it in enumerate([_item(kind), addr_item, _item(fmt_amount(bal.get(k.address, 0)), True),
                                    _item("yes" if k.address in used else ""), _item(k.path)]):
                self.addr_table.setItem(r, c, it)

    def _address_menu(self, pos):
        row = self.addr_table.rowAt(pos.y())
        if row < 0:
            return
        addr = self.addr_table.item(row, 1).data(Qt.UserRole)
        menu = QMenu(self)
        menu.addAction("Copy address", lambda: copy_to_clipboard(addr))
        menu.addAction("Show QR code", lambda: self._show_receive_address(addr))
        menu.addAction("Export private key…", lambda: self._export_key(addr))
        menu.exec(self.addr_table.viewport().mapToGlobal(pos))

    def _export_key(self, addr: str):
        if not self._require_password():
            return
        wif = self.wallet.export_wif(addr)
        QInputDialog.getText(self, "Private key", f"Private key (WIF) for {addr}.\nKeep it secret:",
                             QLineEdit.Normal, wif)

    # ================================================================== private (z)
    def _build_private(self) -> QWidget:
        w, v = _page(scroll=True)
        self.priv_status = set_role(QLabel(""), "hint")
        self.priv_status.setWordWrap(True)
        v.addWidget(self.priv_status)

        top = QHBoxLayout()
        top.setSpacing(12)
        self.st_shielded = Stat("Shielded balance · held by verusd", C.TICKER)
        self.st_deposit = Stat("Node deposit address", C.TICKER)
        top.addWidget(self.st_shielded, 1)
        top.addWidget(self.st_deposit, 1)

        shield_box, sv = card("Shield and unshield",
                              "<b>Shield:</b> 1) Deposit sends transparent VRSC from this wallet to your node. "
                              "2) After 1 confirmation, Shield moves it to a z-address.<br>"
                              "<b>Unshield:</b> use Send private below with \"To my transparent wallet\".")
        row = QHBoxLayout()
        dep_btn = primary(QPushButton("1. Deposit…"))
        dep_btn.clicked.connect(self._deposit)
        sh_btn = primary(QPushButton("2. Shield deposit…"))
        sh_btn.clicked.connect(self._shield)
        row.addWidget(dep_btn)
        row.addWidget(sh_btn)
        row.addStretch()
        sv.addLayout(row)
        top.addWidget(shield_box, 2)
        v.addLayout(top)

        zbox, zv = card("Private z-addresses", "Double-click an address to see the notes and memos it received. "
                                               "Right-click for its QR code and keys.")
        self.z_table = _table(["Address", "Balance (VRSC)"], 0)
        self.z_table.doubleClicked.connect(self._z_notes)
        self.z_table.customContextMenuRequested.connect(self._z_menu)
        self.z_table.setMinimumHeight(120)
        self.z_table.setMaximumHeight(160)
        zv.addWidget(self.z_table)
        zrow = QHBoxLayout()
        new_z = QPushButton("New z-address")
        new_z.clicked.connect(self._new_z_address)
        zrow.addWidget(new_z)
        zrow.addStretch()
        zv.addLayout(zrow)
        v.addWidget(zbox)

        send_box, send_v = card("Send private", "verusd builds the shielded transaction on your node; "
                                                "this takes up to a minute.")
        f = _form()
        send_v.addLayout(f)
        self.z_from = QComboBox()
        self.z_to = QLineEdit(placeholderText="zs… or R… address")
        self.z_to.setFont(mono_font())
        to_row = QHBoxLayout()
        to_row.addWidget(self.z_to)
        mine_btn = QPushButton("To my transparent wallet")
        mine_btn.clicked.connect(lambda: self.z_to.setText(self.wallet.receive_address()))
        to_row.addWidget(mine_btn)
        amt_row = QHBoxLayout()
        self.z_amount = QLineEdit(placeholderText="0.00000000")
        max_btn = QPushButton("Max")
        max_btn.clicked.connect(self._z_max)
        amt_row.addWidget(self.z_amount)
        amt_row.addWidget(max_btn)
        self.z_memo = QLineEdit(placeholderText="Optional encrypted memo (zs recipients only, max 512 bytes)")
        f.addRow("From", self.z_from)
        f.addRow("To", to_row)
        f.addRow("Amount", amt_row)
        f.addRow("Memo", self.z_memo)
        f.addRow("Fee", set_role(QLabel(f"{Z_FEE} VRSC"), "muted"))
        srow = QHBoxLayout()
        srow.addStretch()
        sbtn = primary(QPushButton("Review and send privately"))
        sbtn.clicked.connect(self._z_send)
        srow.addWidget(sbtn)
        send_v.addLayout(srow)
        v.addWidget(send_box)

        log_box, lv = card("Activity")
        self.z_log = QPlainTextEdit(readOnly=True)
        self.z_log.setFont(mono_font())
        self.z_log.setFixedHeight(96)
        self.z_log.setPlaceholderText("Private operations you start appear here.")
        lv.addWidget(self.z_log)
        v.addWidget(log_box)
        v.addStretch()
        return w

    def _fetch_private(self, rpc: VerusRPC) -> dict:
        info_ = rpc.info()
        deposit = self.wallet.data.get("node_deposit_address")
        if not deposit:
            deposit = rpc.new_transparent_address()
            with self.wallet.lock:
                self.wallet.data["node_deposit_address"] = deposit
                self.wallet.save()
        zaddrs = rpc.list_z_addresses()
        balances = [(a, rpc.z_balance(a, 1), rpc.z_balance(a, 0)) for a in zaddrs]
        return {
            "blocks": info_.get("blocks"),
            "private": sum((b for _, b, _ in balances), Decimal(0)),
            "zaddrs": balances,
            "deposit": deposit,
            "deposit_balance": rpc.z_balance(deposit, 1),
            "deposit_pending": rpc.z_balance(deposit, 0),
        }

    def _on_private(self, data: dict):
        self._private_syncing = False
        self.private = data
        r = self.config.rpc
        short = None
        if r.mode == "mcp":
            where = "via the Umbrel MCP server"
        elif isinstance(self.rpc, FallbackRPC) and self.rpc.using_fallback:
            short = "via MCP (direct RPC refused)"
            where = (f"via the Umbrel MCP server, because direct RPC at {r.host}:{r.port} is refused "
                     "(a Verus Node app update probably reset -rpcallowip; see the README)")
        else:
            where = f"at {r.host}:{r.port}"
        self.rpc_label.setText(f"Private: verusd {short or where} · block {data['blocks']:,}")
        self.priv_status.setText(f"Connected to verusd {where}. Private keys for z-addresses "
                                 f"are stored in the node's wallet. Back it up there.")
        self.st_shielded.set(_dec(data["private"]))
        pending = data["deposit_pending"] - data["deposit_balance"]
        self.st_deposit.set(_dec(data["deposit_balance"]),
                            f"{C.TICKER} · {_dec(pending)} unconfirmed" if pending else C.TICKER)

        self.z_table.setRowCount(len(data["zaddrs"]))
        for r_, (addr, bal, bal0) in enumerate(data["zaddrs"]):
            a = _item(addr, data=addr)
            a.setFont(mono_font())
            text = _dec(bal) + (f" (+{_dec(bal0 - bal)} pending)" if bal0 != bal else "")
            self.z_table.setItem(r_, 0, a)
            self.z_table.setItem(r_, 1, _item(text, True))

        current = self.z_from.currentData()
        self.z_from.clear()
        for addr, bal, _ in data["zaddrs"]:
            self.z_from.addItem(f"{addr[:20]}…{addr[-8:]}  ({_dec(bal)})", addr)
        self.z_from.addItem(f"Deposit {data['deposit']}  ({_dec(data['deposit_balance'])})", data["deposit"])
        if current:
            idx = self.z_from.findData(current)
            if idx >= 0:
                self.z_from.setCurrentIndex(idx)
        self._update_totals()

    def _on_private_error(self, msg: str):
        self._private_syncing = False
        self.private = {}
        self.rpc_label.setText("Private: ⚠ verusd unreachable")
        self.priv_status.setText(f"⚠ Cannot use verusd RPC: {msg}")
        self.st_shielded.set("–")
        self.st_deposit.set("–")
        self._update_totals()

    def _zlog(self, text: str):
        self.z_log.appendPlainText(f"[{datetime.datetime.now():%H:%M:%S}] {text}")

    def _new_z_address(self):
        if not self.rpc:
            error(self, "Configure verusd RPC in Settings first.")
            return
        rpc = self.rpc
        run_task(rpc.new_z_address, lambda a: (self._zlog(f"New z-address {a}"), copy_to_clipboard(a),
                                               info(self, f"New private address (copied):\n\n{a}"),
                                               self.refresh()),
                 lambda m: error(self, m))

    def _z_menu(self, pos):
        row = self.z_table.rowAt(pos.y())
        if row < 0:
            return
        addr = self.z_table.item(row, 0).data(Qt.UserRole)
        menu = QMenu(self)
        menu.addAction("Copy address", lambda: copy_to_clipboard(addr))
        menu.addAction("Show QR code", lambda: self._qr_dialog(addr))
        menu.addAction("Received notes and memos…", lambda: self._z_notes_for(addr))
        menu.addAction("Export viewing key…", lambda: self._z_export(addr, viewing=True))
        menu.addAction("Export spending key…", lambda: self._z_export(addr, viewing=False))
        menu.exec(self.z_table.viewport().mapToGlobal(pos))

    def _qr_dialog(self, addr: str):
        dlg = QDialog(self)
        dlg.setWindowTitle("Address")
        v = QVBoxLayout(dlg)
        q = QLabel()
        q.setPixmap(qr_pixmap(addr, 300))
        v.addWidget(q, alignment=Qt.AlignCenter)
        t = QLineEdit(addr, readOnly=True)
        t.setFont(mono_font())
        v.addWidget(t)
        dlg.exec()

    def _z_export(self, addr: str, viewing: bool):
        if not self._require_password():
            return
        rpc = self.rpc
        fn = rpc.export_viewing_key if viewing else rpc.export_spending_key
        run_task(lambda: fn(addr), lambda k: QInputDialog.getText(
            self, "Key", ("Viewing key" if viewing else "Spending key (KEEP SECRET)") + f" for\n{addr}:",
            QLineEdit.Normal, k), lambda m: error(self, m))

    def _z_notes(self, idx):
        self._z_notes_for(self.z_table.item(idx.row(), 0).data(Qt.UserRole))

    def _z_notes_for(self, addr: str):
        rpc = self.rpc

        def show(notes: list[dict]):
            dlg = QDialog(self)
            dlg.setWindowTitle(f"Received on {addr[:16]}…")
            dlg.resize(900, 400)
            v = QVBoxLayout(dlg)
            t = _table(["Confirmations", "Amount (VRSC)", "Memo", "Transaction ID"], 2)
            notes = sorted(notes, key=lambda n: n.get("confirmations", 0))
            t.setRowCount(len(notes))
            for r, n in enumerate(notes):
                for c, it in enumerate([_item(str(n.get("confirmations", ""))),
                                        _item(_dec(n.get("amount", 0)), True),
                                        _item(memo_from_hex(n.get("memo", ""))),
                                        _item(n.get("txid", ""))]):
                    t.setItem(r, c, it)
            v.addWidget(t)
            dlg.exec()

        run_task(lambda: rpc.z_received(addr, 0), show, lambda m: error(self, m))

    def _z_max(self):
        addr = self.z_from.currentData()
        for a, bal, _ in self.private.get("zaddrs", []):
            if a == addr:
                self.z_amount.setText(f"{max(Decimal(0), bal - Z_FEE):.8f}")
                return
        if addr and addr == self.private.get("deposit"):
            self.z_amount.setText(f"{max(Decimal(0), self.private['deposit_balance'] - Z_FEE):.8f}")

    def _z_send(self):
        if not self.rpc:
            error(self, "Configure verusd RPC in Settings first.")
            return
        src = self.z_from.currentData()
        dest = self.z_to.text().strip()
        memo = self.z_memo.text()
        if not src:
            error(self, "Choose an address to send from.")
            return
        if not (is_sapling_address(dest) or is_transparent_address(dest)):
            error(self, "Enter a valid zs… or R… address.")
            return
        try:
            amount = Decimal(self.z_amount.text().strip())
            if amount <= 0 or amount.as_tuple().exponent < -8:
                raise InvalidOperation
        except InvalidOperation:
            error(self, "Enter a valid amount (up to 8 decimals).")
            return
        recipient = {"address": dest, "amount": amount}
        if memo:
            if not is_sapling_address(dest):
                error(self, "Memos can only be sent to zs-addresses.")
                return
            try:
                recipient["memo"] = memo_to_hex(memo)
            except ValueError as e:
                error(self, str(e))
                return
        msg = (f"Send <b>{amount} VRSC</b> privately<br>from <tt>{src}</tt><br>to <tt>{dest}</tt><br><br>"
               f"Fee: {Z_FEE} VRSC")
        if not is_sapling_address(dest):
            msg += "<br><br><i>The recipient is transparent, so this amount will be visible on-chain.</i>"
        if not confirm(self, msg, "Confirm private send") or not self._require_password():
            return
        self._run_z_sendmany(src, [recipient], on_done=lambda: (self.z_amount.clear(), self.z_memo.clear()))

    def _run_z_sendmany(self, src: str, recipients: list[dict], on_done=None):
        rpc = self.rpc

        def work():
            opid = rpc.z_sendmany(src, recipients, 1, Z_FEE)
            return opid, rpc.wait_operation(opid)

        def done(result):
            opid, status = result
            if status.get("status") == "success":
                txid = status.get("result", {}).get("txid", "?")
                self._zlog(f"Success: {txid}")
                if on_done:
                    on_done()
                info(self, f"Private transaction sent.\n\nTransaction ID:\n{txid}")
            else:
                msg = status.get("error", {}).get("message", status.get("status"))
                self._zlog(f"Failed ({opid}): {msg}")
                error(self, f"verusd could not complete the transaction:\n{msg}")
            self.refresh()

        self._zlog(f"Building private transaction from {src[:16]}… (this can take up to a minute)")
        run_task(work, done, lambda m: (self._zlog(f"Error: {m}"), error(self, m)))

    def _deposit(self):
        deposit = self.private.get("deposit")
        if not deposit:
            error(self, "verusd is not connected; cannot get a deposit address.")
            return
        avail = fmt_amount(sum(u.value for u in self.wallet.spendable_utxos()))
        text, ok = QInputDialog.getText(
            self, "Deposit to node",
            f"Amount to move from your transparent wallet to your node's deposit address\n{deposit}\n\n"
            f"Available: {avail} VRSC. Type 'max' to send everything.")
        if not ok or not text.strip():
            return
        send_max = text.strip().lower() == "max"
        try:
            amount = 0 if send_max else parse_amount(text)
        except WalletError as e:
            error(self, str(e))
            return
        self._send_transparent(deposit, amount, send_max,
                               on_sent=lambda: self._zlog("Deposit sent. Shield it after 1 confirmation."))

    def _shield(self):
        if not self.rpc or not self.private:
            error(self, "verusd is not connected.")
            return
        bal = self.private["deposit_balance"]
        if bal <= Z_FEE:
            error(self, "The deposit address has no confirmed funds yet. Deposit first, then wait for "
                        "1 confirmation (about a minute).")
            return
        zaddrs = [a for a, _, _ in self.private["zaddrs"]]
        if not zaddrs:
            error(self, "Create a z-address first.")
            return
        target, ok = QInputDialog.getItem(self, "Shield", f"Shield {_dec(bal - Z_FEE)} VRSC into:",
                                          zaddrs, 0, False)
        if not ok:
            return
        if not self._require_password():
            return
        self._run_z_sendmany(self.private["deposit"], [{"address": target, "amount": bal - Z_FEE}])

    # ================================================================== settings
    def _build_settings(self) -> QWidget:
        w, v = _page(scroll=True)
        e, r = self.config.electrum, self.config.rpc

        ebox, ev = card("Electrum server", "The Verus Electrum server in the Verus Node app on your Umbrel. "
                                           "It looks up your balance and history and broadcasts your payments.")
        f = _form()
        ev.addLayout(f)
        self.s_host = QLineEdit(e.host)
        self.s_port = QSpinBox(maximum=65535, value=e.port)
        self.s_ssl = QCheckBox("Use SSL", checked=e.use_ssl)
        self.s_verify = QCheckBox("Verify certificate (leave off for Umbrel's self-signed certificate)",
                                  checked=e.verify_ssl)
        f.addRow("Host", self.s_host)
        f.addRow("Port", self.s_port)
        f.addRow("", self.s_ssl)
        f.addRow("", self.s_verify)
        test_e = _compact(QPushButton("Test connection"))
        test_e.clicked.connect(self._test_electrum)
        f.addRow("", test_e)
        v.addWidget(ebox)

        rbox, rv = card("verusd RPC", "The Verus daemon on your Umbrel, used for private (z) transactions. "
                                      "Its RPC details are shown in the Verus Node app.")
        f = _form()
        rv.addLayout(f)
        self.r_form = f
        self.r_enabled = QCheckBox("Enable private features", checked=r.enabled)
        self.r_mode = QComboBox()
        self.r_mode.addItem("Direct to verusd RPC port", "direct")
        self.r_mode.addItem("Through the Umbrel MCP server", "mcp")
        self.r_mode.setCurrentIndex(max(0, self.r_mode.findData(r.mode)))
        self.r_mcp_url = QLineEdit(r.mcp_url, placeholderText="http://192.168.1.88:2119/mcp")
        self.r_mcp_token = QLineEdit(r.mcp_token, echoMode=QLineEdit.Password)
        self.r_host = QLineEdit(r.host)
        self.r_port = QSpinBox(maximum=65535, value=r.port)
        self.r_user = QLineEdit(r.user)
        self.r_pass = QLineEdit(r.password, echoMode=QLineEdit.Password)
        self.r_ssl = QCheckBox("Use HTTPS", checked=r.use_ssl)
        f.addRow("", self.r_enabled)
        f.addRow("Connection", self.r_mode)
        f.addRow("Host", self.r_host)
        f.addRow("Port", self.r_port)
        f.addRow("RPC user", self.r_user)
        f.addRow("RPC password", self.r_pass)
        f.addRow("", self.r_ssl)
        f.addRow("MCP server URL", self.r_mcp_url)
        f.addRow("MCP bearer token", self.r_mcp_token)
        test_r = _compact(QPushButton("Test RPC"))
        test_r.clicked.connect(self._test_rpc)
        f.addRow("", test_r)
        v.addWidget(rbox)
        self.r_mode.currentIndexChanged.connect(self._rpc_mode_changed)
        self._rpc_mode_changed()

        other, ov = card("General")
        f = _form()
        ov.addLayout(f)
        self.s_refresh = QSpinBox(minimum=10, maximum=3600, value=self.config.refresh_seconds, suffix=" s")
        f.addRow("Refresh every", self.s_refresh)
        self.s_theme = QComboBox()
        for text, mode in (("Match system", "system"), ("Light", "light"), ("Dark", "dark")):
            self.s_theme.addItem(text, mode)
        self.s_theme.setCurrentIndex(max(0, self.s_theme.findData(self.config.theme)))
        self.s_theme.currentIndexChanged.connect(self._theme_changed)
        f.addRow("Appearance", self.s_theme)
        v.addWidget(other)

        save = primary(QPushButton("Save settings and reconnect"))
        save.clicked.connect(self._save_settings)
        v.addWidget(save, alignment=Qt.AlignRight)
        v.addStretch()
        return w

    def _theme_changed(self):
        self.config.theme = self.s_theme.currentData()
        self.config.save()
        self.apply_theme()

    def apply_theme(self):
        theme.apply(QApplication.instance(), self.config.theme)
        for table in (self.hist_table, self.ov_table):
            table.viewport().update()  # amount colors come from the palette

    def _test_electrum(self):
        c = ElectrumClient(self.s_host.text().strip(), self.s_port.value(), self.s_ssl.isChecked(),
                           self.s_verify.isChecked(), timeout=10)

        def work():
            c.connect()
            h = c.tip()["height"]
            v = c.server_version
            c.close()
            return v, h

        run_task(work, lambda r: info(self, f"Connected: {r[0]}\nBlock height {r[1]:,}"),
                 lambda m: error(self, f"Electrum connection failed:\n{m}"))

    def _rpc_mode_changed(self):
        mcp = self.r_mode.currentData() == "mcp"
        for w in (self.r_host, self.r_port, self.r_user, self.r_pass, self.r_ssl):
            self.r_form.setRowVisible(w, not mcp)
        for w in (self.r_mcp_url, self.r_mcp_token):
            self.r_form.setRowVisible(w, mcp)

    def _rpc_form(self) -> RPCConfig:
        return RPCConfig(enabled=self.r_enabled.isChecked(), mode=self.r_mode.currentData(),
                         host=self.r_host.text().strip(), port=self.r_port.value(), user=self.r_user.text(),
                         password=self.r_pass.text(), use_ssl=self.r_ssl.isChecked(),
                         mcp_url=self.r_mcp_url.text().strip(), mcp_token=self.r_mcp_token.text().strip())

    def _test_rpc(self):
        rpc = make_rpc(self._rpc_form())
        if rpc is None:
            error(self, "Enable private features and fill in the connection details first.")
            return
        run_task(rpc.info, lambda i: info(self, f"verusd {i.get('VRSCversion', i.get('version'))}\n"
                                                f"Blocks: {i.get('blocks'):,}\nConnections: {i.get('connections')}"),
                 lambda m: error(self, f"RPC failed:\n{m}"))

    def _save_settings(self):
        e = self.config.electrum
        e.host, e.port = self.s_host.text().strip(), self.s_port.value()
        e.use_ssl, e.verify_ssl = self.s_ssl.isChecked(), self.s_verify.isChecked()
        self.config.rpc = self._rpc_form()
        self.config.refresh_seconds = self.s_refresh.value()
        self.config.save()
        self.timer.setInterval(self.config.refresh_seconds * 1000)
        self._make_backends()
        self.private = {}
        self.net_label.setText("Reconnecting…")
        self.pill.setText(theme.pill_html("Connecting", "busy"))
        self.refresh()

    # ================================================================== rendering
    def _render_state(self, state: WalletState):
        self.hist_model.set_items(state.history)
        self.ov_model.set_items(state.history[:10])
        n_in = sum(1 for h in state.history if h.delta > 0)
        n_out = sum(1 for h in state.history if h.delta < 0)
        self.hist_summary.setText(f"{len(state.history):,} transactions · {n_in:,} incoming · "
                                  f"{n_out:,} outgoing · {len(state.history) - n_in - n_out:,} to self. "
                                  "Double-click for details, right-click to copy or label.")
        self.hist_notice.setText("⚠ " + "\n⚠ ".join(state.notices))
        self.hist_notice.setVisible(bool(state.notices))
        spendable = sum(u.value for u in self.wallet.spendable_utxos())
        self.send_avail.setText(f"Available: {fmt_amount(spendable)} VRSC"
                                + (f", plus {fmt_amount(state.immature)} of staking rewards still maturing"
                                   if state.immature else "")
                                + (f", {fmt_amount(state.unconfirmed)} unconfirmed" if state.unconfirmed else ""))
        if self.recv_addr.text() != self.wallet.receive_address() and \
                self.recv_addr.text() in self.wallet.data["used"]:
            self._show_receive_address()
        else:
            self._render_addresses()
        self._update_totals()

    def closeEvent(self, event):
        self.timer.stop()
        if self.client:
            self.client.close()
        super().closeEvent(event)
