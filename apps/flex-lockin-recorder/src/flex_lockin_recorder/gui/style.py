"""The light and dark themes, and number formats of the window."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap

GREEN, AMBER, RED, BLUE = "#2e9e5b", "#d08a1d", "#d0453b", "#4a8fd4"  # states, on both themes
LEVEL = re.compile(r"(AO|AI|X|Y)\d+(\.Ref\d+)?")


@dataclass(frozen=True)
class Theme:
    ink: str
    muted: str
    line: str
    border: str
    card: str
    page: str
    field: str
    disabled: str
    selected: str
    accent: str
    warning: str
    curves: tuple[str, ...]  # told apart by colour-blind eyes too
    sweep: str
    earlier: str


LIGHT = Theme(ink="#1d2433", muted="#677084", line="#dde1e8", border="#c6ccd6", card="#ffffff", page="#f3f5f8",
              field="#ffffff", disabled="#8d96a6", selected="#dbe8f6", accent="#1f5fa8", warning="#c0342b",
              curves=("#2a78d6", "#d95f1a", "#1a9c86", "#8b52c9"), sweep="#23804a", earlier="#9aa3b2")
DARK = Theme(ink="#e3e7ee", muted="#98a2b3", line="#323945", border="#465061", card="#1e232b", page="#15181e",
             field="#262c36", disabled="#6b7585", selected="#2b4260", accent="#6aaef5", warning="#ff8278",
             curves=("#3f8fe8", "#d9772f", "#1fa58c", "#a873e0"), sweep="#5fd08d", earlier="#8d96a6")


def sheet(t: Theme) -> str:
    return f"""
QWidget {{ color: {t.ink}; font-family: "Segoe UI"; font-size: 9.5pt; }}
QMainWindow, QDialog, QMessageBox {{ background: {t.page}; }}
QToolTip {{ color: {t.ink}; background: {t.card}; border: 1px solid {t.border}; }}
QFrame#card {{ background: {t.card}; border: 1px solid {t.line}; border-radius: 6px; }}
QLabel#title {{ font-weight: 600; font-size: 10.5pt; }}
QLabel#muted {{ color: {t.muted}; }}
QLabel#warning {{ color: {t.warning}; font-weight: 600; }}
QLineEdit, QPlainTextEdit {{ background: {t.field}; border: 1px solid {t.border}; border-radius: 4px; padding: 3px 6px;
    selection-background-color: {t.accent}; }}
QLineEdit:focus, QPlainTextEdit:focus {{ border-color: {t.accent}; }}
QLineEdit:disabled, QPlainTextEdit:disabled {{ background: {t.page}; color: {t.muted}; }}
QPushButton, QToolButton {{ background: {t.field}; border: 1px solid {t.border}; border-radius: 4px; padding: 4px 10px; }}
QPushButton:hover, QToolButton:hover, QPushButton:focus, QToolButton:focus {{ border-color: {t.accent}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {t.disabled}; background: {t.page}; border-color: {t.line}; }}
QPushButton#record, QPushButton#sweep {{ color: white; font-weight: 600; padding: 8px; border: none; }}
QPushButton#record {{ background: #c0342b; }} QPushButton#record:hover {{ background: #a62b23; }}
QPushButton#record[active="true"] {{ background: {t.field}; color: {t.warning}; border: 1px solid {t.warning}; }}
QPushButton#sweep {{ background: #1f5fa8; }} QPushButton#sweep:hover {{ background: #194e8b; }}
QPushButton#sweep[active="true"] {{ background: {t.field}; color: {t.accent}; border: 1px solid {t.accent}; }}
QPushButton#record:disabled, QPushButton#sweep:disabled {{ background: {t.line}; color: {t.disabled}; }}
QLabel#call {{ color: {AMBER}; font-weight: 600; padding-left: 6px; }}
QToolButton#pause:checked {{ color: {AMBER}; border-color: {AMBER}; font-weight: 600; }}
QListWidget {{ background: {t.field}; border: 1px solid {t.border}; border-radius: 4px; }}
QListWidget::item:disabled {{ color: {t.disabled}; }}
QPushButton#choice {{ text-align: left; padding: 3px 8px; }}
QPushButton#choice::menu-indicator {{ subcontrol-position: right center; right: 6px; }}
QMenu {{ background: {t.card}; border: 1px solid {t.border}; padding: 4px; }}
QMenu::item {{ padding: 5px 26px 5px 12px; border-radius: 3px; }}
QMenu::item:selected {{ background: {t.selected}; }}
QLabel#help {{ color: {t.muted}; border: 1px solid {t.border}; border-radius: 9px; font-size: 8pt; }}
QToolButton#remove {{ padding: 3px 0; }}
QToolButton#theme {{ font-family: "Segoe UI Symbol"; font-size: 11pt; padding: 1px 7px; }}
QPushButton#link {{ border: none; background: transparent; color: {t.accent}; padding: 2px; text-align: left; }}
QPushButton#link:hover {{ text-decoration: underline; }}
QTableWidget {{ background: transparent; border: none; gridline-color: {t.line}; }}
QTableWidget::item:selected {{ background: {t.selected}; color: {t.ink}; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{ background: {t.card}; color: {t.muted}; border: none; border-bottom: 1px solid {t.line}; padding: 3px; }}
QScrollBar {{ background: transparent; border: none; }}
QScrollBar:vertical {{ width: 10px; }} QScrollBar:horizontal {{ height: 10px; }}
QScrollBar::handle {{ background: {t.border}; border-radius: 4px; margin: 1px; min-height: 24px; min-width: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QTabWidget::pane {{ border: none; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{ background: transparent; color: {t.muted}; padding: 3px 2px; margin-right: 16px;
    border: none; border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {t.ink}; font-weight: 600; border-bottom-color: {t.accent}; }}
QProgressBar {{ border: none; background: {t.line}; border-radius: 3px; max-height: 6px; }}
QProgressBar::chunk {{ background: {t.accent}; border-radius: 3px; }}
QSplitter::handle {{ background: transparent; }}
"""


def palette(t: Theme) -> QPalette:
    """For the boxes and arrows that the style sheet leaves to Qt."""
    palette = QPalette()
    role = QPalette.ColorRole
    for name, color in ((role.Window, t.page), (role.Base, t.field), (role.AlternateBase, t.card), (role.Button, t.field),
                        (role.Text, t.ink), (role.WindowText, t.ink), (role.ButtonText, t.ink),
                        (role.PlaceholderText, t.disabled), (role.Highlight, t.selected), (role.HighlightedText, t.ink)):
        palette.setColor(name, QColor(color))
    for name in (role.Text, role.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, name, QColor(t.disabled))
    palette.setColor(QPalette.ColorGroup.Disabled, role.Base, QColor(t.page))
    return palette


@lru_cache
def dot(color: str) -> QIcon:
    """A filled circle, to show a state beside text."""
    pixmap = QPixmap(20, 20)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawEllipse(4, 4, 12, 12)
    painter.end()
    return QIcon(pixmap)


def si(value: float | str | None, unit: str = "", digits: int = 4) -> str:
    """1.234e-6, "V" -> 1.234 µV"""
    if isinstance(value, str):
        return value or "–"
    if value is None or value != value:
        return "–"
    if unit == "V" and abs(value) < 1e-15:
        return "0 V"
    if unit in ("V", "A", "Hz", "T", "Oe", "W", "s", "B", "S/s", "S", "Ω"):
        return pg.siFormat(value, precision=digits, suffix=unit)
    return f"{value:.6g} {unit}".rstrip()


def duration(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"
