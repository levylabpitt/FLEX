"""The plots, and the rows they show."""

from __future__ import annotations

import re
from array import array
from collections.abc import Callable
from datetime import datetime
from html import escape
from os.path import commonprefix
from pathlib import Path

import numpy as np
import pyqtgraph as pg
import pyqtgraph.exporters
from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from flex_lockin_recorder import wiring
from flex_lockin_recorder.gui.style import LEVEL, LIGHT, RED, Theme, si
from flex_lockin_recorder.tdms import load

LABVIEW_EPOCH = 2082844800.0
SPANS = {"All": None, "1 min": 60, "10 min": 600, "1 h": 3600, "6 h": 21600, "24 h": 86400}
REFRESH = {"0.2 s": 0.2, "0.5 s": 0.5, "1 s": 1, "2 s": 2, "5 s": 5, "10 s": 10}
KEPT_SWEEPS = 5
MAX_CURVES = 4  # in a plot
FLAT = 1e-5  # a smaller change, relative to the value, is not zoomed in on
MAX_ROWS = 50000  # older ones are thinned out, so a long cooldown stays quick to draw


class Rows:
    """The rows since the window opened, by column. A column is NaN where it did not exist."""

    def __init__(self):
        self.count = 0
        self.columns: dict[str, array] = {}
        self.units: dict[str, str] = {}
        self.wiring = wiring.NOT_WIRED

    def add(self, row: dict[str, float | str]) -> None:
        row = {name: value for name, value in row.items() if not isinstance(value, str)}
        if self.count >= MAX_ROWS:
            half = self.count // 2
            for name, values in self.columns.items():
                self.columns[name] = values[:half:2] + values[half:]
            self.count = len(self.columns["Time"])
        for name in row.keys() - self.columns.keys():
            self.columns[name] = array("d", [np.nan]) * self.count
        for name, values in self.columns.items():
            values.append(row.get(name, np.nan))
        self.count += 1

    def get(self, name: str) -> np.ndarray:
        if name in self.columns:
            return np.array(self.columns[name])
        return wiring.calculate(name, self.wiring, self.get) if name in wiring.UNITS else np.empty(0)

    def last(self, name: str) -> float:
        return self.columns[name][-1] if self.columns.get(name) else np.nan

    def unit(self, name: str) -> str:
        return "V" if LEVEL.match(name) else self.units.get(name) or wiring.UNITS.get(name, "")

    def names(self) -> list[str]:
        """What is calculated first, then parameters and the lock-in's channels."""
        names = [n for n in self.columns if n != "Time"]
        return [n for n in wiring.quantities(self.wiring) if n not in names] + \
            [n for n in names if not LEVEL.match(n)] + sorted((n for n in names if LEVEL.match(n)), key=_channel_order)


def _channel_order(name: str) -> tuple:
    kind, number, rest = re.fullmatch(r"(AO|AI|X|Y)(\d+)(.*)", name).groups()
    return ("X", "Y", "AI", "AO").index(kind), rest, int(number)


class Choice(QComboBox):
    """A choice from a short list, which is remembered."""

    changed = Signal()

    def __init__(self, items: list[str]):
        super().__init__(minimumWidth=130)
        self.addItems(items)
        self.wanted = ""
        self.activated.connect(lambda _: self.choose(self.currentText()))

    def choose(self, name: str) -> None:
        self.wanted = name
        self.setCurrentText(name)
        self.changed.emit()


class ColumnMenu(QPushButton):
    """A choice from the columns there are, with a submenu for each kind of channel. What was chosen comes
    back when it is there again."""

    changed = Signal()

    def __init__(self):
        super().__init__(minimumWidth=130)
        self.setObjectName("choice")
        self.setMenu(QMenu(self))
        self.wanted = self._default = ""
        self.names: list[str] = []

    def choose(self, name: str) -> None:
        self.wanted = name
        self._show()
        self.changed.emit()

    def offer(self, names: list[str], default: str, groups: dict[str, list[str]]) -> None:
        self._default = default
        every = [*names, *(n for group in groups.values() for n in group)]
        if every != self.names:
            self.names = every
            menu = self.menu()
            menu.clear()
            for name in names:
                self._add(menu, name)
            for title, group in groups.items():
                if group:
                    submenu = menu.addMenu(title)
                    for name in group:
                        self._add(submenu, name)
        self._show()

    def _add(self, menu: QMenu, name: str) -> None:
        menu.addAction(name.replace("&", "&&")).triggered.connect(lambda: self.choose(name))

    def currentText(self) -> str:
        return self.wanted if self.wanted in self.names else self._default

    def _show(self) -> None:
        self.setText(self.currentText().replace("&", "&&"))


def by_kind(names: list[str]) -> dict[str, list[str]]:
    """The lock-in's channels for submenus."""
    return {kind: [n for n in names if (match := LEVEL.match(n)) and match[1] == kind] for kind in ("X", "Y", "AI", "AO")}


def keep_readable(plot: pg.PlotItem, axis: str, columns: list[np.ndarray], log: bool = False) -> None:
    """Do not zoom in on the last digits of values that are all but constant."""
    values = np.concatenate([np.empty(0), *columns])
    values = values[np.isfinite(values)]
    size = np.abs(values).max(initial=0)
    flat = not log and size and np.ptp(values) < FLAT * size
    height = 0.1 * size if flat else None
    plot.vb.setLimits(**{f"min{axis}Range": height, f"max{axis}Range": height})


class Curves(QListWidget):
    """The columns in one plot, ticked in a list. They share an axis, so they have the same unit: ticking
    one of another unit starts over with it."""

    changed = Signal()

    def __init__(self, unit: Callable[[str], str]):
        super().__init__(minimumWidth=190, minimumHeight=190)
        self.unit = unit
        self.wanted: list[str] = []
        self.shown: list[str] = []
        self._names: list[str] = []
        self._default = ""
        self.itemChanged.connect(self._ticked)

    def choose(self, names: str | list[str]) -> None:
        self.wanted = [names] if isinstance(names, str) else list(names)
        self._show()
        self.changed.emit()

    def add(self, name: str) -> None:
        if name not in self.shown:
            self.choose([*[n for n in self.shown if self.unit(n) == self.unit(name)][:MAX_CURVES - 1], name])

    def offer(self, names: list[str], default: str) -> None:
        self._default = default
        if names != self._names:
            self._names = names
            self.blockSignals(True)
            self.clear()
            self.addItems(names)
            self.blockSignals(False)
        self._show()

    def _show(self) -> None:
        self.shown = [n for n in self.wanted if n in self._names] or [n for n in [self._default] if n in self._names]
        full = len(self.shown) >= MAX_CURVES
        self.blockSignals(True)
        for item in (self.item(i) for i in range(self.count())):
            ticked = item.text() in self.shown
            blocked = full and not ticked and self.unit(item.text()) == self.unit(self.shown[0])
            item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | (Qt.ItemFlag.NoItemFlags if blocked else Qt.ItemFlag.ItemIsEnabled))
            item.setCheckState(Qt.CheckState.Checked if ticked else Qt.CheckState.Unchecked)
        self.blockSignals(False)

    def _ticked(self, item: QListWidgetItem) -> None:
        name = item.text()
        if item.checkState() == Qt.CheckState.Checked:
            self.add(name)
        else:  # the last one stays
            self.choose([n for n in self.shown if n != name] or [name])


class Card(QFrame):
    """A titled white panel."""

    def __init__(self, title: str):
        super().__init__()
        self.setObjectName("card")
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(12, 9, 12, 11)
        self.box.setSpacing(7)
        self.bar = QHBoxLayout()
        self.bar.setSpacing(7)
        label = QLabel(title)
        label.setObjectName("title")
        self.bar.addWidget(label)
        label.setVisible(bool(title))
        self.box.addLayout(self.bar)


class PlotCard(Card):
    """Plots with the value under the mouse, and a button for their settings."""

    def __init__(self, title: str):
        super().__init__(title)
        self.cursor_text = QLabel(alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.cursor_text.setObjectName("muted")
        self.cursor_text.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.gear = QToolButton(text="\u2699", toolTip="Choose what is plotted")
        self.gear.setObjectName("theme")
        self.bar.addWidget(self.cursor_text, 1)
        self.bar.addWidget(self.gear)
        self.fields: dict[str, QWidget] = {}  # whose choices are remembered
        self.options = QWidget()  # for the settings window

    def copy_button(self, plot: pg.PlotItem) -> QToolButton:
        """A button that copies the plot as an image, in the light theme to suit slides and notes."""
        button = QToolButton(text="\u29c9", toolTip="Copy this plot as an image")
        button.setObjectName("theme")

        def copy() -> None:
            theme = self.theme
            self.set_theme(LIGHT)
            try:
                exporter = pyqtgraph.exporters.ImageExporter(plot)
                exporter.parameters()["width"] = int(2 * plot.sceneBoundingRect().width())
                exporter.export(copy=True)
            finally:
                self.set_theme(theme)
            QToolTip.showText(button.mapToGlobal(QPoint(0, button.height())), "Copied", button)

        button.clicked.connect(copy)
        return button

    def choices(self) -> dict[str, str | list[str] | bool]:
        return {name: field.isChecked() if isinstance(field, QCheckBox) else field.wanted
                for name, field in self.fields.items()}

    def restore(self, choices: dict[str, str | list[str] | bool]) -> None:
        for name, wanted in choices.items():
            if isinstance(field := self.fields.get(name), QCheckBox):
                field.setChecked(wanted)
            elif field and wanted:
                field.choose(wanted)


class TimePlot(PlotCard):
    """Two plots, each of up to four columns against time or another column."""

    def __init__(self, rows: Rows):
        super().__init__("Live")
        self.rows = rows
        self.pause = QToolButton(text="Pause", checkable=True)
        self.pause.setToolTip("Hold the plots. Recording goes on.")
        self.pause.setObjectName("pause")
        self.pause.toggled.connect(self._pause)
        self.bar.insertWidget(self.bar.indexOf(self.gear), self.pause)
        self._until = np.inf  # the last time shown
        self.y, self.x = [Curves(self._unit), Curves(self._unit)], [ColumnMenu(), ColumnMenu()]
        self.log = [QCheckBox("Logarithmic"), QCheckBox("Logarithmic")]
        self.span = Choice(list(SPANS))
        self.refresh_every = Choice(list(REFRESH))
        self.refresh_every.setToolTip("Plots only, not the file")
        self.fields = {"Top plot": self.y[0], "against": self.x[0], "Bottom plot": self.y[1], "against ": self.x[1],
                       "Show the last": self.span, "Top log": self.log[0], "Bottom log": self.log[1]}
        self._lay_out_options()

        self.view = view = pg.GraphicsLayoutWidget()
        self.theme = LIGHT
        self.axes = [[pg.DateAxisItem() for _ in range(2)], [pg.AxisItem("bottom") for _ in range(2)]]
        self.plots = [view.addPlot(row=i, col=0, axisItems={"bottom": self.axes[0][i]}) for i in range(2)]
        self.curves, self.regions, self.copy = [], [], []
        for plot in self.plots:
            plot.showGrid(x=True, y=True, alpha=0.15)
            plot.getAxis("left").setWidth(80)
            plot.titleLabel.setAttr("justify", "left")
            curves = [plot.plot(connect="finite") for _ in range(MAX_CURVES)]
            for curve in curves:
                curve.setDownsampling(auto=True, method="peak")  # against time only: it needs x to go up
            legend = plot.titleLabel.item
            legend.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse)
            place = len(self.curves)
            legend.linkActivated.connect(lambda name, place=place: self._hide_or_show(place, name))
            region = pg.LinearRegionItem(movable=False, brush=pg.mkBrush(208, 69, 59, 18), pen=pg.mkPen(RED, width=1))
            region.hide()
            plot.addItem(region, ignoreBounds=True)
            self.curves.append(curves)
            self.regions.append(region)
            self._place_copy(plot)
        view.scene().sigMouseMoved.connect(self._moved)
        self.box.addWidget(view, 1)
        self._names: list[str] = []
        self._by_time = [True, True]
        self._slots: list[list[str | None]] = [[None] * MAX_CURVES, [None] * MAX_CURVES]  # a column keeps its colour
        self._hidden: list[set[str]] = [set(), set()]
        for box in (*self.y, *self.x, self.span):
            box.changed.connect(self.choose)
        for box in self.log:
            box.toggled.connect(lambda _: self.choose())

    def _unit(self, name: str) -> str:
        return self.rows.unit(name)

    def _lay_out_options(self) -> None:
        self.presets = {"Resistance and conductance": QPushButton("Resistance and conductance"),
                        "Lock-in signals": QPushButton("Lock-in signals")}
        presets = QHBoxLayout()
        for name, button in self.presets.items():
            button.clicked.connect(lambda _, name=name: self._use_preset(name))
            presets.addWidget(button)
        grid = QGridLayout(self.options)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(7)
        grid.addLayout(presets, 0, 0, 1, 2)
        for column, title in enumerate(("Top plot", "Bottom plot")):
            against = QHBoxLayout()
            against.addWidget(QLabel("against"))
            against.addWidget(self.x[column], 1)
            for row, item in enumerate((QLabel(title), self.y[column], against, self.log[column]), 1):
                grid.addLayout(item, row, column) if item is against else grid.addWidget(item, row, column)
        both = QFormLayout()
        both.addRow("Show the last", self.span)
        both.addRow("Refresh every", self.refresh_every)
        grid.addLayout(both, 5, 0, 1, 2)

    def _use_preset(self, name: str) -> None:
        wired = self.rows.wiring
        ref = f".Ref{wired['reference']}" if wired["reference"] != 1 else ""
        leads = [f"X{wired[lead]}{ref}" for lead in ("plus", "minus") if wired[lead] is not None]
        top, bottom = ((["R 2T", "R 4T"], ["G 2T", "G 4T"]) if name == "Resistance and conductance"
                       else ([f"X{wired['current']}{ref}"], leads or [f"Y{wired['current']}{ref}"]))
        self.y[0].choose(top)
        self.y[1].choose(bottom)

    def _hide_or_show(self, place: int, name: str) -> None:
        self._hidden[place] ^= {name}
        self._draw()

    def _place_copy(self, plot: pg.PlotItem) -> None:
        """Keep the plot's copy button at the right of its title."""
        button = self.copy_button(plot)
        button.setParent(self.view)
        button.setCursor(Qt.CursorShape.ArrowCursor)

        def place() -> None:
            corner = self.view.mapFromScene(plot.sceneBoundingRect().topRight())
            button.move(corner.x() - button.sizeHint().width() - 2, corner.y() + 1)

        plot.vb.sigResized.connect(place)
        self.copy.append(button)

    def set_theme(self, theme: Theme) -> None:
        self.theme = theme
        self.view.setBackground(theme.card)
        for curves in self.curves:
            for curve, color in zip(curves, theme.curves, strict=False):
                curve.setPen(pg.mkPen(color, width=1.8))
        paint([a for axes in self.axes for a in axes] + [p.getAxis("left") for p in self.plots], theme)
        self._draw()

    def show_column(self, name: str, place: int = 0, add: bool = False) -> None:
        self.y[place].add(name) if add else self.y[place].choose(name)

    def show_recording(self, since: float | None, recording: bool) -> None:
        """Shade the time that is recorded."""
        last = min(self.rows.last("Time") - LABVIEW_EPOCH, self._until)
        for region, by_time in zip(self.regions, self._by_time, strict=False):
            if since is None or not by_time or since > self._until:
                region.hide()
            elif recording:
                region.setRegion((since, max(last, since)))
                region.show()

    def _pause(self, paused: bool) -> None:
        self._until = self.rows.last("Time") - LABVIEW_EPOCH if paused else np.inf
        self.pause.setText("Resume" if paused else "Pause")
        self._draw()

    def refresh(self) -> None:
        for button in self.presets.values():
            button.setEnabled(self.rows.wiring["current"] is not None)
            button.setToolTip("" if button.isEnabled() else "Choose the current input below first")
        names = self.rows.names()
        if names != self._names:
            self._names = names
            parameters = [n for n in names if not LEVEL.match(n) and n not in wiring.UNITS]
            second = parameters[0] if parameters else "Y1"
            for x, y, default in zip(self.x, self.y, ("X1", second), strict=False):
                x.offer(["Time", *parameters], "Time",
                        {"Calculated": [n for n in names if n in wiring.UNITS], **by_kind(names)})
                y.offer(names, default)
            self.choose()
        else:
            self._draw()

    def choose(self) -> None:
        for i, (plot, x, y) in enumerate(zip(self.plots, self.x, self.y, strict=False)):
            by_time = x.currentText() == "Time"
            if by_time != self._by_time[i]:
                self._by_time[i] = by_time
                for curve in self.curves[i]:
                    curve.setDownsampling(ds=1, auto=by_time)
                plot.setAxisItems({"bottom": self.axes[0 if by_time else 1][i]})
            slots = self._slots[i] = [name if name in y.shown else None for name in self._slots[i]]
            for name in y.shown:
                if name not in slots:
                    slots[slots.index(None)] = name
            self._hidden[i] &= set(y.shown)
            plot.setLogMode(y=self.log[i].isChecked())
            plot.setLabel("left", commonprefix(y.shown).strip(), units=self.rows.unit(y.shown[0]) or None if y.shown else None)
            against = x.currentText()
            plot.setLabel("bottom", "" if against == "Time" else against, units=self.rows.unit(against) or None)
        same = self.x[0].currentText() == self.x[1].currentText()
        self.plots[1].setXLink(self.plots[0] if same else None)
        self._draw()
        for plot in self.plots:
            plot.enableAutoRange()

    def _draw(self) -> None:
        times = self.rows.get("Time") - LABVIEW_EPOCH
        first, end = 0, int(np.searchsorted(times, self._until, side="right"))
        if (span := SPANS[self.span.currentText()]) and end:
            first = int(np.searchsorted(times, times[end - 1] - span))
        for i, (plot, against) in enumerate(zip(self.plots, self.x, strict=False)):
            x, legend = times if self._by_time[i] else self.rows.get(against.currentText()), []
            shown = []
            for curve, name, color in zip(self.curves[i], self._slots[i], self.theme.curves, strict=False):
                y = self.rows.get(name) if name else np.empty(0)
                hidden = name in self._hidden[i]
                if end and not hidden and x.size == y.size == times.size:
                    curve.setData(x[first:end], y[first:end])
                    shown.append(y[first:end])
                else:
                    curve.clear()
                if name:
                    value = si(y[end - 1], self.rows.unit(name)) if end and y.size == times.size else "–"
                    ink = self.theme.disabled if hidden else self.theme.ink
                    legend.append(f'<span style="color:{self.theme.disabled if hidden else color}">\u25a0</span>&nbsp;'
                                  f'<a href="{escape(name)}" style="color:{ink};text-decoration:none"><b>{escape(name)}</b>'
                                  f'&nbsp;&nbsp;{"hidden" if hidden else value}</a>')
            keep_readable(plot, "Y", shown, self.log[i].isChecked())
            keep_readable(plot, "X", [] if self._by_time[i] or not shown else [x[first:end]])
            plot.setTitle("&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;".join(legend), size="11pt", color=self.theme.ink)

    def _moved(self, position) -> None:
        for plot, by_time, against, box, log in zip(self.plots, self._by_time, self.x, self.y, self.log, strict=False):
            if plot.sceneBoundingRect().contains(position):
                point = plot.vb.mapSceneToView(position)
                try:
                    y = 10 ** point.y() if log.isChecked() else point.y()
                    x = (datetime.fromtimestamp(point.x()).strftime("%H:%M:%S") if by_time
                         else si(point.x(), self.rows.unit(against.currentText())))
                except (OSError, ValueError, OverflowError):
                    return
                self.cursor_text.setText(f"{x},  {si(y, self.rows.unit(box.shown[0]) if box.shown else '')}")


class SweepPlot(PlotCard):
    """The running or last sweep, any column against another, over earlier ones."""

    def __init__(self):
        super().__init__("Sweep")
        self.y, self.x = ColumnMenu(), ColumnMenu()
        for box in (self.y, self.x):
            box.changed.connect(lambda: self._draw(fit=True))
        self.keep = QCheckBox("Compare with earlier sweeps")
        self.keep.toggled.connect(lambda _: self._draw(fit=True))
        self.fields = {"Plot": self.y, "against": self.x, "Compare": self.keep}
        form = QFormLayout(self.options)
        form.setContentsMargins(0, 0, 0, 0)
        for label, field in (("Plot", self.y), ("against", self.x), ("", self.keep)):
            form.addRow(label, field)
        self.wiring = wiring.NOT_WIRED
        self._amplitudes: dict[str, float] = {}  # of the outputs, when the sweep began
        self.plot = pg.PlotWidget()
        self.plot.showGrid(x=True, y=True, alpha=0.15)
        self.plot.getAxis("left").setWidth(80)
        self.old = [self.plot.plot(connect="finite") for _ in range(KEPT_SWEEPS)]
        self.curve = self.plot.plot(connect="finite")
        self.theme = LIGHT
        self.copy = self.copy_button(self.plot.plotItem)
        self.bar.insertWidget(self.bar.indexOf(self.gear), self.copy)
        self.plot.scene().sigMouseMoved.connect(self._moved)
        self.box.addWidget(self.plot, 1)
        self.note = QLabel("No sweep yet")
        self.note.setObjectName("muted")
        self.note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.box.addWidget(self.note)
        self.data: dict[str, np.ndarray] = {}
        self.earlier: list[tuple[list[str], dict[str, np.ndarray]]] = []
        self._swept: list[str] = []  # the outputs that move
        self._levels = np.zeros(2)  # that the first of them goes through
        self._number, self._finished = 0, True

    def set_theme(self, theme: Theme) -> None:
        self.theme = theme
        self.plot.setBackground(theme.card)
        self.curve.setPen(pg.mkPen(theme.sweep, width=1.8))
        for i, curve in enumerate(self.old):
            curve.setPen(pg.mkPen(faded(theme.earlier, 60 + 35 * i), width=1.2))
        paint([self.plot.getAxis("left"), self.plot.getAxis("bottom")], theme)

    def update_from(self, status: dict) -> None:
        sweep = status["state"]["sweep"]
        wired = wiring.with_excitation(status["settings"]["wiring"], status["state"]["lockin"])
        rewired, self.wiring = wired != self.wiring, wired
        if sweep["number"] == 0:
            return
        if sweep["number"] != self._number:
            if self._finished and self.data:
                self.earlier = [*self.earlier, (self._swept, self.data)][-KEPT_SWEEPS:]
            self._number, self._finished, self.data = sweep["number"], False, {}
            ramps = sweep["config"]["sweepChannels"]
            self._swept = [f"AO{r['Channel']}" for r in ramps]
            self._levels = np.array(ramps[0]["Table"] if ramps[0]["Pattern"] == "Table"
                                    else [ramps[0]["Start"], ramps[0]["End"]])
            self._amplitudes = wiring.amplitudes(status["state"]["lockin"])
            self.x.offer([*self._swept, *wiring.quantities(self.wiring)], self._swept[0], {})
            self.note.setText("Sweeping")
            self.note.setToolTip("")
            self._draw(fit=True)
        if self._finished:
            if rewired:
                self._draw(fit=True)
            return
        if status["points"]:
            if status["points_from"] == 0:
                self.data = {}
            for name, values in status["points"].items():
                self.data[name] = np.concatenate([self.data.get(name, np.empty(0)), values])
        if not sweep["running"]:
            self._finished = True
            self._finish(sweep)
        if self.data:
            size = max(map(len, self.data.values()))
            self.data.update((name, np.full(size, value)) for name, value in self._amplitudes.items())
        self._draw()

    def _finish(self, sweep: dict) -> None:
        if sweep["error"]:
            self.note.setText(f"The sweep failed: {sweep['error']}")
            return
        path = Path(sweep["path"])
        self.note.setText(("Stopped early, saved" if sweep["stopped"] else "Saved") + f" as {path.parent.name}/{path.name}")
        self.note.setToolTip(str(path))
        try:
            self.data = {name: column for name, column in load(path).items() if LEVEL.fullmatch(name)}
        except Exception as e:
            self.note.setText(f"Saved as {path.name}, but it could not be read back: {e}")

    def _draw(self, fit: bool = False) -> None:
        if self.data:
            names = [*wiring.quantities(self.wiring), *(n for n in self.data if not n.startswith("AO"))]
            calculated = [n for n in names if n in wiring.UNITS]
            self.y.offer(calculated, "AI1", by_kind(names))
            usual = [n for n in ("V 4T", "I") if n in names]
            self.x.offer([*self._swept, *usual], self._swept[0],
                         {"Calculated": [n for n in calculated if n not in usual], **by_kind(names)})
        against, name = self.x.currentText(), self.y.currentText()
        self.plot.setLabel("left", name, units=wiring.UNITS.get(name, "V"))
        self.plot.setLabel("bottom", against, units=wiring.UNITS.get(against, "V"))
        x, y = self._column(self.data, against), self._column(self.data, name)
        if not x.size or x.size != y.size:
            self.curve.clear()
        else:
            if not self._finished:  # leave out the output's value from before the ramp
                off = np.abs(self.data[self._swept[0]] - self._levels[0])
                near = np.flatnonzero(off <= 0.05 * np.ptp(self._levels))
                x, y = (x[near[0]:], y[near[0]:]) if near.size else ([], [])
            self.curve.setData(x, y)
            keep_readable(self.plot.plotItem, "Y", [y])
            keep_readable(self.plot.plotItem, "X", [x])
        shown = [(self._column(d, against), self._column(d, name)) for swept, d in self.earlier
                 if against in swept or against not in self._swept] if self.keep.isChecked() else []
        shown = [(x, y) for x, y in shown if x.size and x.size == y.size]
        for curve, data in zip(self.old, [([], [])] * (KEPT_SWEEPS - len(shown)) + shown, strict=False):
            curve.setData(*data)
        if fit:
            self.plot.enableAutoRange()

    def _column(self, data: dict[str, np.ndarray], name: str) -> np.ndarray:
        if name in wiring.UNITS:
            return wiring.calculate(name, self.wiring, lambda column: self._column(data, column))
        return data.get(name, np.empty(0))

    def _moved(self, position) -> None:
        if self.plot.sceneBoundingRect().contains(position):
            point = self.plot.plotItem.vb.mapSceneToView(position)
            self.cursor_text.setText(f"{si(point.x(), wiring.UNITS.get(self.x.currentText(), 'V'))},  "
                                     f"{si(point.y(), wiring.UNITS.get(self.y.currentText(), 'V'))}")


def paint(axes: list[pg.AxisItem], theme: Theme) -> None:
    for axis in axes:
        axis.setPen(theme.muted)
        axis.setTextPen(theme.muted)


def faded(color: str, alpha: int):
    color = pg.mkColor(color)
    color.setAlpha(alpha)
    return color
