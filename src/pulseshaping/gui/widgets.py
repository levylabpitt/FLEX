"""Small reusable widgets."""

from __future__ import annotations

import logging

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QFrame, QHBoxLayout, QLabel, QPushButton,
                               QSizePolicy, QSpinBox, QWidget)

from ..slm.dualmask import N_PIXELS, PixelMap

COLORS = {"ok": "#2e9d48", "busy": "#e0a100", "error": "#d1342f", "off": "#9a9a9a"}
PEN = {
    "live": pg.mkPen("#1f77b4", width=1),
    "ref": pg.mkPen("#8c8c8c", width=1),
    "target": pg.mkPen("k", width=2, style=Qt.DashLine),
    "pred": pg.mkPen("#2ca02c", width=1.5),
    "meas": pg.mkPen("#d62728", width=1.2),
    "a": pg.mkPen("#1f77b4", width=1.2),
    "b": pg.mkPen("#ff7f0e", width=1.2),
}
TRACE_COLORS = ["#9467bd", "#8c564b", "#e377c2", "#17becf", "#bcbd22", "#7f7f7f"]


class StatusLight(QWidget):
    def __init__(self, size: int = 14):
        super().__init__()
        self._color = QColor(COLORS["off"])
        self.setFixedSize(size, size)

    def set_state(self, state: str) -> None:
        self._color = QColor(COLORS.get(state, state))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(self._color)
        p.setPen(Qt.NoPen)
        p.drawEllipse(1, 1, self.width() - 2, self.height() - 2)


class StatusRow(QWidget):
    """light | bold title | detail text | [button]"""

    def __init__(self, title: str, button_text: str | None = None):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.light = StatusLight()
        self.title = QLabel(f"<b>{title}</b>")
        self.title.setMinimumWidth(95)
        self.detail = QLabel("")
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.detail.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        lay.addWidget(self.light)
        lay.addWidget(self.title)
        lay.addWidget(self.detail, 1)
        self.button = None
        if button_text:
            self.button = QPushButton(button_text)
            self.button.setMinimumWidth(100)
            lay.addWidget(self.button)

    def set(self, state: str, text: str, button_text: str | None = None) -> None:
        self.light.set_state(state)
        self.detail.setText(text)
        if button_text and self.button:
            self.button.setText(button_text)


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
        major = [float(swl[j]) for j in stripes if j % step == 0 and j in inside]
        return [(1.0, major)]

    def tickStrings(self, values, scale, spacing):
        if self.pixelmap is None:
            return [""] * len(values)
        swl = self.pixelmap.wavelength()
        return [str(int(np.argmin(np.abs(swl - v)))) for v in values]


def stripe_plot(title: str = "", ylabel: str = "Counts") -> tuple[pg.PlotWidget, StripeAxis]:
    """Wavelength plot with a stripe-number top axis."""
    top = StripeAxis()
    pw = pg.PlotWidget(axisItems={"top": top})
    pw.showAxis("top")
    pw.setLabel("bottom", "Wavelength", units="nm")
    pw.getAxis("bottom").enableAutoSIPrefix(False)
    pw.setLabel("left", ylabel)
    pw.showGrid(x=True, y=True, alpha=0.2)
    if title:
        pw.setTitle(title)
    return pw, top


def dspin(lo, hi, val, step=1.0, decimals=2, suffix="", width=None) -> QDoubleSpinBox:
    w = QDoubleSpinBox()
    w.setRange(lo, hi)
    w.setDecimals(decimals)
    w.setSingleStep(step)
    w.setValue(val)
    if suffix:
        w.setSuffix(" " + suffix)
    w.setKeyboardTracking(False)
    if width:
        w.setFixedWidth(width)
    return w


def ispin(lo, hi, val, step=1, suffix="", width=None) -> QSpinBox:
    w = QSpinBox()
    w.setRange(lo, hi)
    w.setSingleStep(step)
    w.setValue(val)
    if suffix:
        w.setSuffix(" " + suffix)
    w.setKeyboardTracking(False)
    if width:
        w.setFixedWidth(width)
    return w


def combo(items, current=None) -> QComboBox:
    c = QComboBox()
    c.addItems(list(items))
    if current is not None:
        c.setCurrentText(current)
    return c


def hline() -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.HLine)
    f.setFrameShadow(QFrame.Sunken)
    return f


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
