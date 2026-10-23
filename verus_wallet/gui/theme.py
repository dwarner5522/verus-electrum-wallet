"""Look and feel: the Verus Node app's palette (Verus blue #3165d4) for Qt.

The colors are the same design tokens as the Umbrel Verus Node app's style.css, including its
dark variant, so the wallet and the node look like one product.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QStyleFactory, QVBoxLayout

ASSETS = Path(__file__).with_name("assets")
FONT_FAMILY = "Inter"


@dataclass(frozen=True)
class Palette:
    blue: str
    blue_deep: str
    blue_soft: str
    page: str
    card: str
    line: str
    text: str
    muted: str
    good: str
    warn: str
    bad: str
    accent: str  # blue used for text and figures; lighter in dark mode so it stays readable
    dark: bool


LIGHT = Palette(blue="#3165d4", blue_deep="#2550b0", blue_soft="#e8effc", page="#f4f7fd", card="#ffffff",
                line="#dde5f5", text="#14213d", muted="#5b6b8c", good="#1f9d6b", warn="#b7791f",
                bad="#c53030", accent="#3165d4", dark=False)
DARK = Palette(blue="#3165d4", blue_deep="#2550b0", blue_soft="#1a2a4d", page="#0a1120", card="#111b30",
               line="#1f2d4b", text="#eef3ff", muted="#94a5c8", good="#34c08a", warn="#e0a43a",
               bad="#f06262", accent="#7da2f2", dark=True)

_current = LIGHT


def current() -> Palette:
    return _current


def system_is_dark() -> bool:
    hints = QGuiApplication.styleHints()
    if hasattr(hints, "colorScheme"):
        return hints.colorScheme() == Qt.ColorScheme.Dark
    return False


def load_fonts() -> None:
    for ttf in sorted((ASSETS / "fonts").glob("*.ttf")):
        QFontDatabase.addApplicationFont(str(ttf))


def apply(app: QApplication, mode: str = "system") -> Palette:
    """mode: "system", "light" or "dark"."""
    global _current
    dark = system_is_dark() if mode == "system" else mode == "dark"
    p = _current = DARK if dark else LIGHT
    app.setStyle(QStyleFactory.create("Fusion"))

    font = QFont(FONT_FAMILY, 10)
    font.setHintingPreference(QFont.PreferNoHinting)
    app.setFont(font)

    pal = QPalette()
    for role, color in ((QPalette.Window, p.page), (QPalette.WindowText, p.text), (QPalette.Base, p.card),
                        (QPalette.AlternateBase, p.blue_soft), (QPalette.Text, p.text),
                        (QPalette.Button, p.card), (QPalette.ButtonText, p.text),
                        (QPalette.Highlight, p.blue), (QPalette.HighlightedText, "#ffffff"),
                        (QPalette.ToolTipBase, p.card), (QPalette.ToolTipText, p.text),
                        (QPalette.PlaceholderText, p.muted), (QPalette.Link, p.accent),
                        (QPalette.Mid, p.line), (QPalette.Midlight, p.line), (QPalette.Light, p.card),
                        (QPalette.Dark, p.line), (QPalette.Shadow, p.line)):
        pal.setColor(role, QColor(color))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, role, QColor(p.muted))
    app.setPalette(pal)
    app.setStyleSheet(stylesheet(p))
    app.setWindowIcon(app_icon())
    return p


def stylesheet(p: Palette) -> str:
    return f"""
* {{ font-family: "{FONT_FAMILY}"; outline: 0; }}
QMainWindow, QDialog, QWidget#page {{ background: {p.page}; }}
QLabel {{ color: {p.text}; background: transparent; }}
QLabel[role="h2"] {{ font-size: 15px; font-weight: 600; }}
QLabel[role="hint"] {{ color: {p.muted}; font-size: 13px; }}
QLabel[role="muted"] {{ color: {p.muted}; }}
QLabel[role="notice"] {{ color: {p.bad}; font-weight: 500; }}
QLabel[role="field"] {{ color: {p.muted}; font-size: 13px; }}

/* Blue masthead, as on the node app */
QFrame#masthead {{
    background: qlineargradient(x1:0, y1:0, x2:0.35, y2:1, stop:0 {p.blue}, stop:1 {p.blue_deep});
    border: 0;
}}
QFrame#masthead QLabel, QFrame#banner QLabel {{ color: #ffffff; }}
QFrame#banner {{
    background: qlineargradient(x1:0, y1:0, x2:0.35, y2:1, stop:0 {p.blue}, stop:1 {p.blue_deep});
    border-radius: 14px;
}}
QLabel#mastTitle {{ font-size: 21px; font-weight: 600; }}
QLabel#mastSub {{ color: rgba(255, 255, 255, 0.8); font-size: 13px; }}
QLabel#heroLabel {{ color: rgba(255, 255, 255, 0.8); font-size: 13px; }}
QLabel#heroDetail {{ color: rgba(255, 255, 255, 0.9); font-size: 13px; }}
QFrame#masthead QLabel#pill {{
    background: #ffffff; color: {p.blue_deep}; border-radius: 14px;
    padding: 5px 14px; font-size: 13px; font-weight: 600;
}}

QTabBar#nav {{ background: transparent; }}
QTabBar#nav::tab {{
    color: rgba(255, 255, 255, 0.85); background: transparent; border: 0;
    padding: 7px 16px; margin: 0 4px 0 0; border-radius: 15px; font-size: 13px; font-weight: 600;
}}
QTabBar#nav::tab:hover:!selected {{ background: rgba(255, 255, 255, 0.16); color: #ffffff; }}
QTabBar#nav::tab:selected {{ background: #ffffff; color: {p.blue_deep}; }}

/* Cards and stat tiles */
QFrame#card, QFrame#stat {{ background: {p.card}; border: 1px solid {p.line}; border-radius: 16px; }}
QFrame#qrcard {{ background: #ffffff; border: 1px solid {p.line}; border-radius: 16px; }}
QLabel#statTitle {{ color: {p.muted}; font-size: 12px; }}
QLabel#statValue {{ color: {p.accent}; font-size: 22px; font-weight: 600; }}
QLabel#statUnit {{ color: {p.muted}; font-size: 12px; }}

/* Inputs */
QLineEdit, QSpinBox, QComboBox, QPlainTextEdit {{
    background: {p.card}; color: {p.text}; border: 1px solid {p.line}; border-radius: 10px;
    padding: 6px 10px; selection-background-color: {p.blue}; selection-color: #ffffff;
}}
QPlainTextEdit {{ padding: 6px; }}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {{ border: 1px solid {p.blue}; }}
QLineEdit:read-only {{ background: {p.blue_soft}; }}
QLineEdit:disabled {{ color: {p.muted}; background: {p.page}; }}
QComboBox::drop-down {{ border: 0; width: 26px; }}
QComboBox QAbstractItemView {{
    background: {p.card}; border: 1px solid {p.line}; selection-background-color: {p.blue_soft};
    selection-color: {p.text}; padding: 4px;
}}
QSpinBox::up-button, QSpinBox::down-button {{ border: 0; width: 18px; }}

/* Buttons: pill shaped like the node app's; outlined by default, solid blue when primary */
QPushButton {{
    background: transparent; color: {p.accent}; border: 1px solid {p.line}; border-radius: 16px;
    padding: 7px 18px; font-weight: 600;
}}
QPushButton:hover {{ background: {p.blue_soft}; }}
QPushButton:pressed {{ background: {p.line}; }}
QPushButton:disabled {{ color: {p.muted}; border-color: {p.line}; }}
QPushButton[primary="true"] {{ background: {p.blue}; color: #ffffff; border: 0; padding: 8px 20px; }}
QPushButton[primary="true"]:hover {{ background: {p.blue_deep}; }}
QPushButton[primary="true"]:disabled {{ background: {p.line}; color: {p.muted}; }}

QCheckBox, QRadioButton {{ color: {p.text}; spacing: 8px; }}

/* Tables */
QTableView, QTableWidget {{
    background: {p.card}; color: {p.text}; border: 0; gridline-color: transparent;
    selection-background-color: {p.blue_soft}; selection-color: {p.text};
}}
QTableView::item {{ border-bottom: 1px solid {p.line}; padding: 0 10px 0 4px; }}
QTableView::item:selected {{ background: {p.blue_soft}; color: {p.text}; }}
QHeaderView {{ background: {p.card}; border: 0; }}
QHeaderView::section {{
    background: {p.card}; color: {p.muted}; border: 0; border-bottom: 1px solid {p.line};
    padding: 6px 10px 8px 4px; font-size: 12px; font-weight: 500;
}}
QTableCornerButton::section {{ background: {p.card}; border: 0; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle {{ background: {p.line}; border-radius: 3px; min-height: 30px; min-width: 30px; }}
QScrollBar::handle:hover {{ background: {p.muted}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QMenuBar {{ background: {p.card}; color: {p.text}; border-bottom: 1px solid {p.line}; }}
QMenuBar::item {{ padding: 5px 10px; background: transparent; border-radius: 6px; }}
QMenuBar::item:selected {{ background: {p.blue_soft}; }}
QMenu {{ background: {p.card}; color: {p.text}; border: 1px solid {p.line}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 6px 18px; border-radius: 6px; }}
QMenu::item:selected {{ background: {p.blue_soft}; color: {p.text}; }}
QMenu::separator {{ height: 1px; background: {p.line}; margin: 4px 8px; }}

QStatusBar {{ background: {p.card}; color: {p.muted}; border-top: 1px solid {p.line}; font-size: 12px; }}
QStatusBar QLabel {{ color: {p.muted}; padding: 2px 6px; }}
QToolTip {{ background: {p.card}; color: {p.text}; border: 1px solid {p.line}; padding: 4px 8px; }}
"""


# ---------------------------------------------------------------------- icons
def svg_pixmap(name: str, size: int) -> QPixmap:
    renderer = QSvgRenderer(QByteArray((ASSETS / name).read_bytes()))
    ratio = QGuiApplication.primaryScreen().devicePixelRatio() if QGuiApplication.primaryScreen() else 1.0
    pm = QPixmap(int(size * ratio), int(size * ratio))
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing)
    renderer.render(painter, QRectF(0, 0, pm.width(), pm.height()))
    painter.end()
    pm.setDevicePixelRatio(ratio)
    return pm


def app_icon() -> QIcon:
    return QIcon(str(ASSETS / "verus-app-icon.svg"))


# ---------------------------------------------------------------------- building blocks
def set_role(label: QLabel, role: str) -> QLabel:
    label.setProperty("role", role)
    return label


def primary(button):
    """Mark a button as the solid blue main action."""
    button.setProperty("primary", True)
    button.setCursor(Qt.PointingHandCursor)
    return button


def card(title: str | None = None, hint: str | None = None) -> tuple[QFrame, QVBoxLayout]:
    """A white rounded card with an optional heading; returns the card and its content layout."""
    frame = QFrame(objectName="card")
    v = QVBoxLayout(frame)
    v.setContentsMargins(22, 18, 22, 18)
    v.setSpacing(10)
    if title:
        v.addWidget(set_role(QLabel(title), "h2"))
    if hint:
        h = set_role(QLabel(hint), "hint")
        h.setWordWrap(True)
        v.addWidget(h)
    return frame, v


class Stat(QFrame):
    """A small tile: muted title, big blue figure, muted unit (the node app's .stat)."""

    def __init__(self, title: str, unit: str = ""):
        super().__init__(objectName="stat")
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(2)
        self.title = QLabel(title, objectName="statTitle")
        self.value = QLabel("–", objectName="statValue")
        self.value.setFont(numeric_font(self.value.font()))
        self.value.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.unit = QLabel(unit, objectName="statUnit")
        v.addWidget(self.title)
        v.addWidget(self.value)
        v.addWidget(self.unit)

    def set(self, value: str, unit: str | None = None):
        self.value.setText(value)
        if unit is not None:
            self.unit.setText(unit)


def banner(title: str, subtitle: str = "") -> QFrame:
    """Blue header with the Verus mark, for dialogs."""
    frame = QFrame(objectName="banner")
    h = QHBoxLayout(frame)
    h.setContentsMargins(18, 14, 18, 14)
    h.setSpacing(12)
    logo = QLabel()
    logo.setPixmap(svg_pixmap("verus-icon-white.svg", 36))
    h.addWidget(logo)
    v = QVBoxLayout()
    v.setSpacing(0)
    v.addWidget(QLabel(title, objectName="mastTitle"))
    if subtitle:
        v.addWidget(QLabel(subtitle, objectName="mastSub"))
    h.addLayout(v, 1)
    return frame


def numeric_font(base: QFont | None = None) -> QFont:
    """Inter with tabular figures, so columns of amounts line up."""
    f = QFont(base) if base is not None else QFont(FONT_FAMILY)
    if hasattr(f, "setFeature"):
        f.setFeature(QFont.Tag("tnum"), 1)
    return f


def hero_amount_html(amount: str, unit: str, size: int = 40) -> str:
    """Big balance with smaller decimals, e.g. 1,181<small>.86031765</small> VRSC."""
    whole, _, frac = amount.partition(".")
    small = int(size * 0.6)
    return (f"<span style='font-size:{size}px; font-weight:700'>{whole}</span>"
            f"<span style='font-size:{small}px; font-weight:600'>{'.' + frac if frac else ''}</span>"
            f"<span style='font-size:{int(size * 0.42)}px; font-weight:600'>&nbsp;&nbsp;{unit}</span>")


def pill_html(text: str, state: str) -> str:
    """Status pill text with a colored dot: state is "ok", "busy", "error" or anything else (amber)."""
    color = {"ok": LIGHT.good, "busy": LIGHT.blue, "error": LIGHT.bad}.get(state, LIGHT.warn)
    return f"<span style='color:{color}; font-size:15px'>●</span>&nbsp;{text}"
