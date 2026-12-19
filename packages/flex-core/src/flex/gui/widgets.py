"""Widgets shared by FLEX's app windows (all colours from :mod:`flex.gui.theme`)."""

from __future__ import annotations

import logging
import threading
from typing import Any

import pyqtgraph as pg
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QTextCharFormat
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from flex.gui import theme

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

def style_plot(pw: pg.PlotWidget, title: str) -> None:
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
    style_plot(pw, title)
    if legend:
        add_legend(pw)
    return pw


def add_legend(pw: pg.PlotWidget):
    return pw.addLegend(offset=(-10, 10), brush=pg.mkBrush(21, 23, 26, 200), pen=pg.mkPen(theme.BORDER),
                        labelTextColor=theme.TEXT)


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


class LogPanel(QPlainTextEdit):
    """The app's log: every record of its logger, coloured by level."""

    COLORS = {logging.WARNING: theme.WARN, logging.ERROR: theme.ERROR}

    def __init__(self):
        super().__init__()
        self.setReadOnly(True)
        self.setMaximumBlockCount(5000)
        self.setStyleSheet("font-family: Consolas, 'Cascadia Mono', monospace; font-size: 9.5pt;")
        self.handler = QtLogHandler()
        self.handler.record.connect(self.append_record)

    def append_record(self, text: str, level: int) -> None:
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(self.COLORS.get(level, theme.TEXT)))
        cur = self.textCursor()
        cur.movePosition(cur.MoveOperation.End)
        cur.insertText(text + "\n", fmt)
        self.setTextCursor(cur)


def badge(text: str, color: str, tooltip: str = "") -> QLabel:
    """A small coloured label: SIMULATED, FLEX · station, ..."""
    label = QLabel(f" {text} ")
    label.setStyleSheet(f"background:{color}; color:white; font-weight:600; border-radius:3px; padding:1px 4px;")
    label.setToolTip(tooltip)
    return label


class FlexBadge(QLabel):
    """Who has an app's instrument, kept current: the app works through FLEX, FLEX released
    the instrument to this window, or FLEX is not involved (hidden).

    It asks the station every few seconds, off the GUI thread (``flex.appkit.flex_status``).
    ``instrument``: the class path of the app's instrument. ``through_station``: the window
    uses the station's instrument rather than its own. ``simulated``: the window runs a
    simulation, so FLEX holding the real one is no conflict. ``changed`` carries every new
    status.
    """

    changed = Signal(dict)
    _polled = Signal(dict)

    def __init__(self, instrument: str, *, through_station: bool, station_name: str | None = None,
                 simulated: bool = False, address: str = "", interval_ms: int = 3000,
                 released_tip: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.instrument, self.through_station, self.simulated = instrument, through_station, simulated
        self.address, self.released_tip = address, released_tip
        self.status: dict[str, Any] = {"state": "held" if through_station else "off", "station": station_name,
                                       "instrument": None}
        self._asking = False
        self._polled.connect(self._show)
        self._show(self.status)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.poll)
        self._timer.start(interval_ms)
        self.poll()

    def poll(self) -> None:
        """Ask the station again (at most one question at a time)."""
        if self._asking:
            return
        self._asking = True
        threading.Thread(target=self._ask, daemon=True, name="flex-badge").start()

    def _ask(self) -> None:
        from flex.appkit import flex_status

        try:
            status = flex_status(self.instrument, self.address, client="app badge")
        finally:
            self._asking = False
        try:
            self._polled.emit(status)
        except RuntimeError:
            pass  # the window closed meanwhile

    def _paint(self, text: str, color: str, tip: str) -> None:
        self.setText(f" {text} ")
        self.setStyleSheet(f"background:{color}; color:white; font-weight:600; border-radius:3px; padding:1px 4px;")
        self.setToolTip(tip)
        self.setVisible(True)

    def _show(self, status: dict) -> None:
        changed = (status.get("state"), status.get("instrument")) != (self.status.get("state"), self.status.get("instrument"))
        self.status = status
        state, name, station = status.get("state"), status.get("instrument") or "it", status.get("station") or "FLEX"
        if self.through_station:
            if state == "held":
                self._paint(f"FLEX · {station}", theme.ACCENT,
                            "Working through this PC's FLEX station: it holds the hardware.\n"
                            "While a run controls the station, changes from here are refused.")
            elif state == "released":
                self._paint("FLEX released it", theme.WARN,
                            f"FLEX released {name} for a program to open the hardware itself, so this "
                            "window's requests are refused.\nClose this window and open it again to use the "
                            "device directly, or acquire it again in the dashboard (Setup, Apps).")
            else:
                self._paint("FLEX not answering", theme.ERROR,
                            "This window works through FLEX, and the station does not answer.")
        elif state == "released":
            self._paint("Released from FLEX", theme.OFF, self.released_tip or (
                f"FLEX released {name} (station {station}), so this window has the hardware.\n"
                "Close this window, then acquire it again in the dashboard (Setup, Apps)."))
        elif state == "held" and not self.simulated:
            self._paint("FLEX has it too", theme.WARN,
                        f"FLEX's station {station} also runs {name}. If it is not simulated there, "
                        "release it in the dashboard (Setup, Apps) before using the hardware here.")
        else:
            self.setVisible(False)
        if changed:
            self.changed.emit(dict(status))


class FlexLinkBadge(QLabel):
    """For an app that owns its hardware and serves it (``flex.appkit.AppServer``): whether
    FLEX's station is connected to it, and whether a FLEX run holds it right now.

    It asks the station every few seconds, off the GUI thread (``flex.appkit.flex_link``),
    and the app's own server for the lease. ``held`` carries the run holding the instrument,
    or "" when it lets go: the window locks its controls meanwhile.
    """

    held = Signal(str)
    _polled = Signal(dict)

    def __init__(self, server: Any, *, interval_ms: int = 3000, parent: QWidget | None = None):
        super().__init__(parent)
        self.server = server
        self.status: dict[str, Any] = {"state": "off", "station": None, "instrument": None, "error": None}
        self.holder = ""
        self._asking = False
        self._polled.connect(self._show)
        self._show(self.status)
        self._lease_timer = QTimer(self)
        self._lease_timer.timeout.connect(self._check_lease)
        self._lease_timer.start(500)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.poll)
        self._timer.start(interval_ms)
        self.poll()

    def poll(self) -> None:
        if self._asking or self.server is None:
            return
        self._asking = True
        threading.Thread(target=self._ask, daemon=True, name="flex-link").start()

    def _ask(self) -> None:
        from flex.appkit import flex_link

        try:
            status = flex_link(self.server.port, client=f"{self.server.title} badge")
        finally:
            self._asking = False
        try:
            self._polled.emit(status)
        except RuntimeError:
            pass  # the window closed meanwhile

    def _check_lease(self) -> None:
        holder = (self.server.lease() if self.server is not None else None) or ""
        if holder != self.holder:
            self.holder = holder
            self._show(self.status)
            self.held.emit(holder)

    def _paint(self, text: str, color: str, tip: str) -> None:
        self.setText(f" {text} ")
        self.setStyleSheet(f"background:{color}; color:white; font-weight:600; border-radius:3px; padding:1px 4px;")
        self.setToolTip(tip)
        self.setVisible(True)

    def _show(self, status: dict) -> None:
        self.status = status
        state, station = status.get("state"), status.get("station") or "FLEX"
        name, port = status.get("instrument") or "it", self.server.port if self.server else ""
        if self.holder:
            self._paint("FLEX run · locked", theme.WARN,
                        f"{self.holder} is using this instrument.\n"
                        "You can watch everything here; the controls unlock when the run ends.")
        elif state == "connected":
            self._paint(f"FLEX · {station}", theme.ACCENT,
                        f"FLEX's station {station} uses this app as '{name}' (port {port}).\n"
                        "Runs, the dashboard and ELVIS work through this window's hardware.")
        elif state == "failed":
            self._paint("FLEX not connected", theme.WARN,
                        f"FLEX lists '{name}' but could not connect: {status.get('error')}\n"
                        "Connect it in the dashboard (Setup, Apps).")
        elif state == "absent":
            self._paint("Not in FLEX", theme.OFF,
                        f"FLEX runs without this app. To use it from FLEX, add to flex.toml:\n"
                        f"[instruments.<name>]\ndriver = \"flex.remote\"\naddress = \"tcp://localhost:{port}\"")
        else:
            self._paint("FLEX off", theme.OFF, f"FLEX is not running. This app serves its instrument "
                                               f"on port {port} for when it is.")
