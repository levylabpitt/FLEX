"""Small reusable widgets (all colours from :mod:`theme`)."""

from __future__ import annotations

import logging

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..dualmask import N_PIXELS, PixelMap
from . import theme

STATE_COLORS = {"ok": theme.OK, "busy": theme.BUSY, "error": theme.ERROR, "off": theme.OFF}
PEN = {
    "live": theme.pen("live", 1.2),
    "ref": theme.pen("ref", 1.0),
    "target": theme.pen("target", 1.8, dash=True),
    "pred": theme.pen("pred", 1.6),
    "meas": theme.pen("meas", 1.3),
    "a": theme.pen("a", 1.3),
    "b": theme.pen("b", 1.3),
    "phase": theme.pen("phase", 1.6),
}
TRACE_COLORS = theme.TRACE_COLORS


# -- status indicators ---------------------------------------------------------------------------

class StatusLight(QWidget):
    def __init__(self, size: int = 10):
        super().__init__()
        self._color = QColor(theme.OFF)
        self.setFixedSize(size, size)

    def set_state(self, state: str) -> None:
        self._color = QColor(STATE_COLORS.get(state, state))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(self._color)
        p.setPen(Qt.NoPen)
        p.drawEllipse(0, 0, self.width(), self.height())


class StatusChip(QPushButton):
    """Compact, clickable status: ● Name  short text."""

    def __init__(self, name: str):
        super().__init__()
        self.setFlat(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet("QPushButton { border: none; background: transparent; padding: 2px 6px; }"
                           f"QPushButton:hover {{ background: {theme.FIELD}; border-radius: 4px; }}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 0, 6, 0)
        lay.setSpacing(6)
        self.light = StatusLight(9)
        self.name = QLabel(f"<b>{name}</b>")
        self.text = QLabel("")
        self.text.setProperty("muted", True)
        for w in (self.light, self.name, self.text):
            w.setAttribute(Qt.WA_TransparentForMouseEvents)
            lay.addWidget(w)

    def set(self, state: str, text: str, tooltip: str = "") -> None:
        self.light.set_state(state)
        self.text.setText(text)
        self.setToolTip(tooltip)
        self.setMinimumWidth(self.layout().sizeHint().width())


class StatusRow(QWidget):
    """light | title | detail text | [button]  (used on the Status tab)."""

    def __init__(self, title: str, button_text: str | None = None):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 4)
        self.light = StatusLight(12)
        self.title = QLabel(f"<b>{title}</b>")
        self.title.setMinimumWidth(110)
        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.detail.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        lay.addWidget(self.light)
        lay.addWidget(self.title)
        lay.addWidget(self.detail, 1)
        self.button = None
        if button_text:
            self.button = QPushButton(button_text)
            self.button.setMinimumWidth(110)
            lay.addWidget(self.button)

    def set(self, state: str, text: str, button_text: str | None = None) -> None:
        self.light.set_state(state)
        self.detail.setText(text)
        if button_text and self.button:
            self.button.setText(button_text)


# -- plots ------------------------------------------------------------------------------------------

class StripeAxis(pg.AxisItem):
    """Top axis showing SLM stripe numbers at their wavelengths (nm plots)."""

    def __init__(self, *a, **kw):
        super().__init__("top", *a, **kw)
        self.pixelmap: PixelMap | None = None
        self.setLabel("SLM stripe")

    def set_pixelmap(self, pm: PixelMap | None) -> None:
        self.pixelmap = pm
        self.picture = None
        self.update()

    def tickValues(self, minVal, maxVal, size):
        if self.pixelmap is None:
            return []
        swl = self.pixelmap.wavelength()
        stripes = np.arange(N_PIXELS)
        inside = stripes[(swl >= min(minVal, maxVal)) & (swl <= max(minVal, maxVal))]
        if inside.size < 2:
            return []
        span = inside.max() - inside.min()
        step = next((s for s in (5, 10, 20, 50, 100, 200) if span / s <= 10), 200)
        return [(1.0, [float(swl[j]) for j in inside if j % step == 0])]

    def tickStrings(self, values, scale, spacing):
        if self.pixelmap is None:
            return [""] * len(values)
        swl = self.pixelmap.wavelength()
        return [str(int(np.argmin(np.abs(swl - v)))) for v in values]


def _style_plot(pw: pg.PlotWidget, title: str) -> None:
    pw.showGrid(x=True, y=True, alpha=theme.GRID_ALPHA)
    if title:
        pw.setTitle(title, color=theme.MUTED, size="10pt")
    pw.getPlotItem().getViewBox().setBorder(pg.mkPen(theme.BORDER))
    for ax in ("left", "bottom", "top", "right"):
        a = pw.getAxis(ax)
        a.setPen(pg.mkPen(theme.BORDER))
        a.setTextPen(pg.mkPen(theme.PLOT_FG))


def make_plot(title: str = "", xlabel: str = "", ylabel: str = "", legend: bool = True) -> pg.PlotWidget:
    pw = pg.PlotWidget()
    if xlabel:
        pw.setLabel("bottom", xlabel)
    if ylabel:
        pw.setLabel("left", ylabel)
    _style_plot(pw, title)
    if legend:
        add_legend(pw)
    return pw


def add_legend(pw: pg.PlotWidget):
    return pw.addLegend(offset=(-10, 10), brush=pg.mkBrush(21, 23, 26, 200), pen=pg.mkPen(theme.BORDER),
                        labelTextColor=theme.TEXT)


def stripe_plot(title: str = "", ylabel: str = "Counts", legend: bool = False) -> tuple[pg.PlotWidget, StripeAxis]:
    """Wavelength plot with a stripe-number top axis."""
    top = StripeAxis()
    pw = pg.PlotWidget(axisItems={"top": top})
    pw.showAxis("top")
    pw.setLabel("bottom", "Wavelength", units="nm")
    pw.getAxis("bottom").enableAutoSIPrefix(False)
    pw.setLabel("left", ylabel)
    _style_plot(pw, title)
    if legend:
        add_legend(pw)
    return pw, top


def note_item(text: str = "", color: str = theme.WARN) -> pg.TextItem:
    return pg.TextItem(text, color=color, anchor=(0, 0))


# -- layout helpers -----------------------------------------------------------------------------------

def side_panel(*widgets, min_chars: int = 34) -> QScrollArea:
    """Scrollable control column whose minimum width follows the font size."""
    inner = QWidget()
    v = QVBoxLayout(inner)
    v.setContentsMargins(2, 0, 8, 0)
    v.setSpacing(8)
    for w in widgets:
        v.addWidget(w)
    v.addStretch(1)
    scroll = QScrollArea()
    scroll.setWidget(inner)
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setMinimumWidth(inner.fontMetrics().averageCharWidth() * min_chars + 40)
    return scroll


def plots_and_controls(plots: QWidget, controls: QWidget, controls_width: int = 380) -> QSplitter:
    """Plot area | resizable control column."""
    sp = QSplitter(Qt.Horizontal)
    sp.addWidget(plots)
    sp.addWidget(controls)
    sp.setStretchFactor(0, 1)
    sp.setStretchFactor(1, 0)
    sp.setCollapsible(0, False)
    sp.setCollapsible(1, False)
    sp.setSizes([1000, controls_width])
    return sp


def tab_page(content: QWidget) -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(8, 8, 8, 8)
    lay.addWidget(content)
    return w


def muted(text: str = "", wrap: bool = True) -> QLabel:
    lab = QLabel(text)
    lab.setProperty("muted", True)
    lab.setWordWrap(wrap)
    return lab


def warn_label(text: str = "") -> QLabel:
    lab = QLabel(text)
    lab.setProperty("warn", True)
    lab.setWordWrap(True)
    return lab


def primary(btn: QPushButton) -> QPushButton:
    btn.setProperty("primary", True)
    return btn


def dspin(lo, hi, val, step=1.0, decimals=2, suffix="", width=None) -> QDoubleSpinBox:
    w = QDoubleSpinBox()
    w.setRange(lo, hi)
    w.setDecimals(decimals)
    w.setSingleStep(step)
    w.setValue(val)
    if suffix:
        w.setSuffix(" " + suffix)
    w.setKeyboardTracking(False)
    w.setMinimumWidth(width or 110)
    return w


def ispin(lo, hi, val, step=1, suffix="", width=None) -> QSpinBox:
    w = QSpinBox()
    w.setRange(lo, hi)
    w.setSingleStep(step)
    w.setValue(val)
    if suffix:
        w.setSuffix(" " + suffix)
    w.setKeyboardTracking(False)
    w.setMinimumWidth(width or 90)
    return w


def combo(items, current=None) -> QComboBox:
    c = QComboBox()
    c.addItems(list(items))
    if current is not None:
        c.setCurrentText(current)
    c.setMinimumWidth(120)
    return c


class QtLogHandler(QObject, logging.Handler):
    """Forwards log records (from any thread) to the GUI via a signal."""

    record = Signal(str, int)

    def __init__(self):
        QObject.__init__(self)
        logging.Handler.__init__(self)
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def emit(self, rec):  # noqa: D401 (logging API)
        try:
            self.record.emit(self.format(rec), rec.levelno)
        except RuntimeError:
            pass
