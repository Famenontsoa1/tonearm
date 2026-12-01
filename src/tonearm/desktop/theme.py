"""Colours, fonts and the application stylesheet.

A dark "listening room" look: graphite panels, cover art up front, one accent
colour (teal by default, switchable in Settings) and amber for anything that
needs a second look. Big titles use Bricolage Grotesque; everything else Manrope.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication, QStyleFactory

BG = "#0E1113"
PANEL = "#161A1D"
RAISED = "#1D2226"
RAISED2 = "#252C31"
FIELD = "#111517"
LINE = "#262C30"
LINE2 = "#3A4246"
TEXT = "#E9EEED"
TEXT2 = "#A3AEAD"
TEXT3 = "#8B9796"
WHITE = "#FFFFFF"
ON_ACCENT = "#08201B"
AMBER = "#F0B45A"
AMBER_TEXT = "#F7C977"
BLUE = "#6CB4FF"
RED = "#F07A70"
IDLE = "#5F6B6B"
GLASS = "#0A0D0F"
GLASS_EDGE = "#1E2427"
METER_OFF = "#1B2A2A"

ACCENTS = {"teal": "#5FD3BC", "amber": "#F0B45A", "violet": "#A99BFF", "blue": "#6CB4FF"}
ACCENT_NAMES = {"teal": "Teal", "amber": "Amber", "violet": "Violet", "blue": "Blue"}

UI_FONT = "Manrope"
DISPLAY_FONT = "Bricolage Grotesque"

_accent = ACCENTS["teal"]


def accent() -> str:
    return _accent


def set_accent(name_or_hex: str) -> None:
    global _accent
    _accent = ACCENTS.get(name_or_hex, name_or_hex if str(name_or_hex).startswith("#") else ACCENTS["teal"])


def qcolor(hex_: str, alpha: float = 1.0) -> QColor:
    c = QColor(hex_)
    c.setAlphaF(alpha)
    return c


def rgba(hex_: str, alpha: float) -> str:
    c = QColor(hex_)
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {int(round(alpha * 255))})"


def level_color(level: str) -> str:
    return {"ok": _accent, "busy": BLUE, "warn": AMBER, "error": RED, "idle": IDLE}.get(level, IDLE)


def load_fonts() -> bool:
    folder = Path(__file__).parent / "fonts"
    ok = False
    for f in sorted(folder.glob("*.ttf")):
        if QFontDatabase.addApplicationFont(str(f)) >= 0:
            ok = True
    return ok


def font(size: int, weight: int = 400, display: bool = False) -> QFont:
    f = QFont(DISPLAY_FONT if display else UI_FONT)
    f.setPixelSize(size)
    f.setWeight(QFont.Weight(weight))
    if display:
        f.setLetterSpacing(QFont.PercentageSpacing, 98)
    return f


def stylesheet() -> str:
    a = _accent
    return f"""
* {{ outline: none; }}
QWidget {{ color: {TEXT}; }}
QMainWindow, QDialog, QWidget#root {{ background: {BG}; }}
QFrame#panel {{ background: {PANEL}; border-radius: 12px; }}
QFrame#card {{ background: {RAISED}; border-radius: 12px; }}
QFrame#sheet {{ background: #191E21; border: 1px solid #2A3135; border-radius: 16px; }}
QFrame#rule {{ background: {LINE}; max-height: 1px; min-height: 1px; }}
QLabel {{ background: transparent; }}
QLabel[role="h1"] {{ font-family: "{DISPLAY_FONT}"; font-weight: 800; font-size: 46px; }}
QLabel[role="h2"] {{ font-family: "{DISPLAY_FONT}"; font-weight: 800; font-size: 28px; }}
QLabel[role="h3"] {{ font-size: 16px; font-weight: 800; }}
QLabel[role="muted"] {{ color: {TEXT2}; }}
QLabel[role="small"] {{ color: {TEXT2}; font-size: 12px; }}
QLabel[role="faint"] {{ color: {TEXT3}; font-size: 12px; font-weight: 700; }}
QLabel[role="accent"] {{ color: {a}; font-weight: 800; }}
QLabel[role="warn"] {{ color: {AMBER_TEXT}; font-weight: 800; }}
QLabel[role="field"] {{ color: {TEXT2}; font-size: 12px; font-weight: 800; }}
QLabel[role="field"][dirty="true"] {{ color: {a}; }}
QPushButton {{ background: transparent; color: {TEXT}; border: 1px solid {LINE2}; border-radius: 19px;
  padding: 0 16px; min-height: 38px; font-weight: 700; }}
QPushButton:hover {{ border-color: {TEXT3}; }}
QPushButton:pressed {{ background: {RAISED2}; }}
QPushButton:disabled {{ color: {IDLE}; border-color: #2C3439; }}
QPushButton:focus {{ border-color: #8FE6D6; }}
QPushButton[kind="primary"]:focus, QPushButton[kind="light"]:focus, QPushButton[kind="chip"]:focus {{
  border: 2px solid #8FE6D6; }}
QPushButton[kind="nav"]:focus, QPushButton[kind="ghost"]:focus, QPushButton[kind="seg"]:focus {{
  border: 1px solid #8FE6D6; }}
QPushButton[kind="primary"] {{ background: {a}; color: {ON_ACCENT}; border: 0; font-weight: 800; }}
QPushButton[kind="primary"]:hover {{ background: {QColor(a).lighter(110).name()}; }}
QPushButton[kind="primary"]:disabled {{ background: #2C3439; color: #7E8A89; }}
QPushButton[kind="light"] {{ background: {TEXT}; color: {BG}; border: 0; font-weight: 800; }}
QPushButton[kind="light"]:hover {{ background: {WHITE}; }}
QPushButton[kind="ghost"] {{ border: 0; }}
QPushButton[kind="ghost"]:hover {{ background: {RAISED2}; }}
QPushButton[kind="link"] {{ border: 0; padding: 0; min-height: 22px; color: #C3CCD9; font-size: 13px; font-weight: 600; text-align: left; }}
QPushButton[kind="link"]:hover {{ color: {WHITE}; }}
QPushButton[kind="chip"] {{ background: {RAISED2}; border: 0; border-radius: 17px; min-height: 34px; padding: 0 14px; }}
QPushButton[kind="chip"]:checked {{ background: {TEXT}; color: {BG}; font-weight: 800; }}
QPushButton[kind="chip"][tone="warn"] {{ color: {AMBER}; }}
QPushButton[kind="chip"][tone="warn"]:checked {{ color: {BG}; background: {AMBER}; }}
QPushButton[kind="seg"] {{ background: transparent; border: 0; border-radius: 8px; min-height: 32px; padding: 0 12px;
  color: {TEXT2}; font-size: 13px; }}
QPushButton[kind="seg"]:checked {{ background: #2C3439; color: {WHITE}; }}
QPushButton[kind="nav"] {{ border: 0; border-radius: 8px; min-height: 36px; padding: 0 10px; text-align: left;
  color: #C9D2D1; font-weight: 600; }}
QPushButton[kind="nav"]:hover {{ background: #1E2428; color: {WHITE}; }}
QPushButton[kind="nav"]:checked {{ background: {RAISED2}; color: {WHITE}; font-weight: 800; }}
QPushButton[kind="option"] {{ background: {RAISED}; border: 1px solid #2A3135; border-radius: 10px; min-height: 52px;
  padding: 6px 14px; text-align: left; }}
QPushButton[kind="option"]:checked {{ border-color: {a}; background: {rgba(a, 0.10)}; }}
QFrame#segments {{ background: {FIELD}; border-radius: 10px; }}
QLineEdit, QComboBox, QSpinBox {{ background: {FIELD}; border: 1px solid #2E363B; border-radius: 8px; padding: 0 12px;
  min-height: 38px; selection-background-color: {a}; selection-color: {ON_ACCENT}; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{ border-color: {a}; }}
QLineEdit[dirty="true"] {{ border-color: {a}; }}
QLineEdit[compact="true"] {{ min-height: 30px; border-radius: 6px; padding: 0 10px; background: #15191B; border-color: {LINE}; }}
QLineEdit#search {{ background: #22282C; border: 0; border-radius: 20px; padding-left: 14px; min-height: 40px; }}
QComboBox::drop-down {{ border: 0; width: 26px; }}
QComboBox QAbstractItemView {{ background: {RAISED}; border: 1px solid #2A3135; selection-background-color: {RAISED2};
  selection-color: {WHITE}; outline: 0; padding: 4px; }}
QCheckBox {{ spacing: 10px; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 5px; border: 2px solid {IDLE}; background: transparent; }}
QCheckBox::indicator:checked {{ background: {a}; border-color: {a}; }}
QRadioButton::indicator {{ width: 16px; height: 16px; border-radius: 9px; border: 2px solid {IDLE}; }}
QRadioButton::indicator:checked {{ border-color: {a}; background: {a}; }}
QTableView, QTreeView, QListView {{ background: transparent; border: 0; alternate-background-color: transparent;
  selection-background-color: {RAISED2}; selection-color: {WHITE}; gridline-color: transparent; }}
QTableView::item, QTreeView::item {{ border: 0; padding: 0 6px; }}
QTableView::item:selected, QTreeView::item:selected {{ background: {RAISED2}; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{ background: transparent; color: {TEXT3}; font-size: 12px; font-weight: 700; border: 0;
  border-bottom: 1px solid {LINE}; padding: 8px 6px; }}
QTableCornerButton::section {{ background: transparent; border: 0; }}
QScrollArea {{ background: transparent; border: 0; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #283035; border-radius: 2px; min-height: 40px; }}
QScrollBar::handle:vertical:hover {{ background: #3A4246; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: #283035; border-radius: 2px; min-width: 40px; }}
QScrollBar::handle:horizontal:hover {{ background: #3A4246; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QMenu {{ background: {RAISED}; border: 1px solid #2A3135; border-radius: 10px; padding: 6px; }}
QMenu::item {{ padding: 8px 18px; border-radius: 6px; }}
QMenu::item:selected {{ background: {RAISED2}; }}
QMenu::separator {{ height: 1px; background: {LINE}; margin: 6px 4px; }}
QMenuBar {{ background: {BG}; }}
QMenuBar::item:selected {{ background: {RAISED2}; }}
QToolTip {{ background: {RAISED}; color: {TEXT}; border: 1px solid #2A3135; padding: 6px; }}
QPlainTextEdit, QTextBrowser {{ background: {FIELD}; border: 1px solid {LINE}; border-radius: 8px; padding: 6px; }}
QTabWidget::pane {{ border: 0; }}
QTabBar {{ qproperty-drawBase: 0; }}
QTabBar::tab {{ background: transparent; padding: 8px 14px; color: {TEXT2}; font-weight: 700; }}
QTabBar::tab:selected {{ color: {WHITE}; border-bottom: 2px solid {a}; }}
QSplitter::handle {{ background: transparent; }}
"""


def apply(app: QApplication, accent_name: str = "teal") -> None:
    set_accent(accent_name)
    app.setStyle(QStyleFactory.create("Fusion"))
    pal = QPalette()
    for role, col in ((QPalette.Window, BG), (QPalette.WindowText, TEXT), (QPalette.Base, FIELD),
                      (QPalette.AlternateBase, PANEL), (QPalette.Text, TEXT), (QPalette.Button, RAISED),
                      (QPalette.ButtonText, TEXT), (QPalette.BrightText, WHITE), (QPalette.ToolTipBase, RAISED),
                      (QPalette.ToolTipText, TEXT), (QPalette.PlaceholderText, TEXT3), (QPalette.Highlight, _accent),
                      (QPalette.HighlightedText, ON_ACCENT), (QPalette.Link, _accent)):
        pal.setColor(role, QColor(col))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor(IDLE))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(IDLE))
    app.setPalette(pal)
    if load_fonts():
        app.setFont(font(14))
    app.setStyleSheet(stylesheet())


def refresh(app: QApplication, accent_name: str) -> None:
    """Switch the accent colour while the app runs."""
    set_accent(accent_name)
    pal = app.palette()
    pal.setColor(QPalette.Highlight, QColor(_accent))
    pal.setColor(QPalette.Link, QColor(_accent))
    app.setPalette(pal)
    app.setStyleSheet(stylesheet())
    for w in app.allWidgets():
        w.update()
