"""The main window. It only shows the recorder, which runs in a process of its own (service.py)."""

from __future__ import annotations

import json
import logging
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import pyqtgraph as pg
from PySide6.QtCore import QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from flex.gui.widgets import FlexBadge
from flex_lockin_recorder import PORT, TITLE, wiring
from flex_lockin_recorder.gui.dialogs import (
    Connections,
    LargeText,
    PlotSettings,
    health,
    note,
    show,
    table,
    warning,
)
from flex_lockin_recorder.gui.link import Link
from flex_lockin_recorder.gui.plots import REFRESH, Card, Rows, SweepPlot, TimePlot
from flex_lockin_recorder.gui.style import (
    AMBER,
    BLUE,
    DARK,
    GREEN,
    LEVEL,
    LIGHT,
    RED,
    dot,
    duration,
    palette,
    sheet,
    si,
)
from flex_lockin_recorder.instrument import PATTERNS

DC = {"AO": "AO DC", "AI": "AI DC"}  # the lock-in sends the mean of these
CALL_SHOWN = 10.0  # s that the window tells of a call from elsewhere
TABLE_HELP = "Write the table as numbers separated by commas: 0, 0.1, 0"


class Comments(QPlainTextEdit):
    left = Signal()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.left.emit()


class Ramp(NamedTuple):
    """The fields of one swept output."""

    channel: QSpinBox
    start: QDoubleSpinBox
    end: QDoubleSpinBox
    pattern: QComboBox
    remove: QToolButton
    table: QLineEdit

    def config(self) -> dict:
        """In the format of ``Lockin.set_sweep``."""
        table = [float(v) for v in self.table.text().replace(";", ",").split(",") if v.strip()] if self.is_table else []
        start, end = (table[0], table[-1]) if table else (self.start.value(), self.end.value())
        return {"Enable?": True, "Channel": self.channel.value(), "Start": start, "End": end,
                "Pattern": self.pattern.currentData(), "Table": table}

    def show_config(self, config: dict) -> None:
        self.channel.setValue(config["Channel"])
        self.start.setValue(config["Start"])
        self.end.setValue(config["End"])
        self.pattern.setCurrentIndex(PATTERNS.index(config["Pattern"]))
        self.table.setText(", ".join(f"{v:g}" for v in config["Table"]))

    @property
    def is_table(self) -> bool:
        return self.pattern.currentData() == "Table"


class Ramps(QWidget):
    """The swept outputs."""

    changed = Signal()

    def __init__(self):
        super().__init__()
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(5)
        for column, text in enumerate(("Output", "From", "To", "Pattern")):
            label = QLabel(text)
            label.setObjectName("muted")
            self.grid.addWidget(label, 0, column)
        self.grid.setColumnStretch(1, 1)
        self.grid.setColumnStretch(2, 1)
        self.rows: list[Ramp] = []
        self._next = 1
        self.add()

    def add(self) -> None:
        used = {row.channel.value() for row in self.rows}
        channel = QSpinBox(minimum=1, maximum=64, prefix="AO")
        channel.setValue(next(n for n in range(1, 65) if n not in used))
        start, end = (QDoubleSpinBox(minimum=-10, maximum=10, decimals=4, singleStep=0.01, suffix=" V")
                      for _ in range(2))
        for box in (channel, start, end):
            box.valueChanged.connect(lambda _: self.changed.emit())
            box.setButtonSymbols(box.ButtonSymbols.NoButtons)
        pattern = QComboBox()
        for i, name in enumerate(PATTERNS):
            pattern.addItem(name.split()[-1], name)
            pattern.setItemData(i, name, Qt.ItemDataRole.ToolTipRole)
        table = QLineEdit(placeholderText="Values in V: 0, 0.1, 0", visible=False)
        table.textChanged.connect(lambda _: self.changed.emit())
        row = Ramp(channel, start, end, pattern, QToolButton(text="×", toolTip="Remove this output"), table)
        row.remove.setObjectName("remove")
        row.remove.setFixedWidth(24)
        pattern.currentIndexChanged.connect(lambda _: self._pattern_chosen(row))
        row.remove.clicked.connect(lambda: self.remove(row))
        for column, widget in enumerate(row[:-1]):
            self.grid.addWidget(widget, self._next, column)
        self.grid.addWidget(table, self._next + 1, 0, 1, 5)
        self._next += 2
        self.rows.append(row)
        self._show_remove()

    def remove(self, row: Ramp) -> None:
        self.rows.remove(row)
        for widget in row:
            widget.deleteLater()
        self._show_remove()

    def _pattern_chosen(self, row: Ramp) -> None:
        row.start.setEnabled(not row.is_table)
        row.end.setEnabled(not row.is_table)
        row.table.setVisible(row.is_table)
        self.changed.emit()

    def _show_remove(self) -> None:
        for row in self.rows:
            row.remove.setVisible(len(self.rows) > 1)
        self.changed.emit()

    def channels(self) -> list[dict]:
        """The swept outputs in the format of ``Lockin.set_sweep``. ValueError if a table is not numbers."""
        return [row.config() for row in self.rows]

    def show_channels(self, channels: list[dict]) -> None:
        while len(self.rows) < len(channels):
            self.add()
        while len(self.rows) > len(channels):
            self.remove(self.rows[-1])
        for row, config in zip(self.rows, channels, strict=False):
            row.show_config(config)


class Window(QMainWindow):
    def __init__(self, port: int = PORT, settings: QSettings | None = None, sim: bool = False):
        super().__init__()
        self.setWindowTitle(TITLE + (" (simulated)" if sim else ""))
        self.resize(1440, 880)
        self.layout_settings = settings or QSettings("Levylab", "lockin-recorder")
        self.rows = Rows()
        self.status: dict | None = None
        self.up = self.busy = self.recording = self.sweeping = False
        self.held = ""  # the FLEX run that holds the recorder
        self._call: tuple[str, str, float] | None = None  # the last from elsewhere: client, method, time
        self._closing = False
        self._id = 0
        self._shown_settings: dict = {}

        self.port, self.link = port, Link(port, sim)
        self.connections = Connections(self.link, self)
        self.time_plot, self.sweep_plot = TimePlot(self.rows), SweepPlot()
        self.plot_settings = [PlotSettings(self.time_plot, "Live plots", self), PlotSettings(self.sweep_plot, "Sweep plot", self)]
        for dialog in self.plot_settings:
            dialog.wiring.changed.connect(self._rewire)
        plots = QSplitter(Qt.Orientation.Vertical)
        plots.addWidget(self.time_plot)
        plots.addWidget(self.sweep_plot)
        plots.setSizes([520, 330])
        plots.setHandleWidth(10)
        self.columns = QSplitter()
        self.columns.setHandleWidth(10)
        for widget in (self._controls(), plots, self._values()):
            self.columns.addWidget(widget)
        self.columns.setStretchFactor(1, 1)
        self.columns.setSizes([345, 735, 340])
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(10)
        layout.addLayout(self._header())
        layout.addWidget(self.columns, 1)
        self.setCentralWidget(central)
        for keys, button in (("Ctrl+R", self.record), ("Ctrl+Return", self.sweep)):
            QShortcut(QKeySequence(keys), self, activated=button.click)
        if geometry := self.layout_settings.value("geometry"):
            self.restoreGeometry(geometry)
        for card, choices in zip((self.time_plot, self.sweep_plot), json.loads(self.layout_settings.value("plots", "[]")), strict=False):
            card.restore(choices)

        system_dark = QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        self.dark = self.layout_settings.value("dark", system_dark, type=bool)
        self._set_theme()
        self.link.connected.connect(self._connected)
        self.link.status.connect(self._show)
        self.link.lost.connect(self._lost)
        self.link.others.connect(self._called)
        self._enable()
        self.link.start()

    # -- layout ------------------------------------------------------------

    def _header(self) -> QHBoxLayout:
        self.header = QHBoxLayout()
        self.header.setSpacing(6)
        self.lockin_chip = self._chip("Lock-in", AMBER, "Starting")
        self.start_lockin = QPushButton("Start lock-in")
        self.start_lockin.clicked.connect(lambda: self._ask("start_lockin"))
        self.start_lockin.hide()
        self.call_label = QLabel()
        self.call_label.setObjectName("call")
        self.flex = FlexBadge(SimpleNamespace(port=self.port, title=TITLE, lease=lambda: self.held))
        self.chips = QHBoxLayout()
        self.chips.setSpacing(6)
        self.instrument_chips: list[QPushButton] = []
        connections = QPushButton("Instruments and parameters...")
        connections.clicked.connect(self._open_connections)
        self.header.addWidget(self.lockin_chip)
        self.header.addWidget(self.start_lockin)
        self.header.addWidget(self.flex)
        self.header.addLayout(self.chips)
        self.header.addWidget(self.call_label)
        self.header.addStretch()
        self.header.addWidget(connections)
        self.theme_button = QToolButton()
        self.theme_button.setObjectName("theme")
        self.theme_button.clicked.connect(self._switch_theme)
        self.header.addWidget(self.theme_button)
        return self.header

    def _chip(self, text: str, color: str, tip: str) -> QPushButton:
        chip = QPushButton(dot(color), text, toolTip=tip)
        chip.clicked.connect(self._open_connections)
        return chip

    def _controls(self) -> QWidget:
        data = Card("Data")
        self.folder = QLineEdit(placeholderText="Choose a folder")
        self.folder.editingFinished.connect(lambda: self._typed("folder", self.folder))
        browse = QToolButton(text="...", toolTip="Choose the folder")
        browse.clicked.connect(self._browse)
        self.open_folder = QToolButton(text="↗", toolTip="Open the folder")
        self.open_folder.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.folder.text())))
        folder = QHBoxLayout()
        folder.setSpacing(4)
        for widget in (self.folder, browse, self.open_folder):
            folder.addWidget(widget)
        self.name = QLineEdit()
        self.name.editingFinished.connect(lambda: self._typed("name", self.name))
        self.comments = Comments()
        self.comments.setFixedHeight(44)
        self.comments.left.connect(self._comments_left)
        form = self._form(data)
        form.addRow("Folder", folder)
        form.addRow("File name", self.name)
        enlarge = QToolButton(text="\u2922", toolTip="Larger box")
        enlarge.setObjectName("theme")
        enlarge.clicked.connect(self._enlarge_comments)
        comments = QHBoxLayout()
        comments.setSpacing(4)
        comments.addWidget(self.comments)
        comments.addWidget(enlarge, 0, Qt.AlignmentFlag.AlignTop)
        form.addRow("Comments", comments)

        time_log = Card("Time log")
        self.interval = QDoubleSpinBox(minimum=0.05, maximum=86400, value=1, decimals=2,
                                       suffix=" s", keyboardTracking=False)
        self.interval.setToolTip("Each row is the mean of all samples in this time")
        self.interval.valueChanged.connect(lambda value: self._edited("interval", value))
        self.time_plot.refresh_every.changed.connect(
            lambda: self._edited("refresh", REFRESH[self.time_plot.refresh_every.currentText()]))
        self.record = QPushButton("Start recording", toolTip="Ctrl+R")
        self.record.setObjectName("record")
        self.record.clicked.connect(self._record)
        self.record_text = note()
        self._form(time_log).addRow("Save a row every", self.interval)
        time_log.box.addWidget(self.record)
        time_log.box.addWidget(self.record_text)

        sweep = Card("Sweep")
        self.ramps = Ramps()
        self.sweep_edited = QTimer(self, singleShot=True, interval=400)  # ms, not to send every keystroke
        self.sweep_edited.timeout.connect(self._send_sweep)
        self.ramps.changed.connect(self._sweep_changed)
        add = QPushButton("+ Add output")
        add.setObjectName("link")
        add.clicked.connect(self.ramps.add)
        self.time = QDoubleSpinBox(minimum=0.1, maximum=86400, value=30, decimals=1, suffix=" s")
        self.wait = QDoubleSpinBox(minimum=0, maximum=3600, value=1, decimals=1, suffix=" s")
        self.wait.setToolTip("At the start value, for the filters to settle")
        self.time.valueChanged.connect(lambda _: self._sweep_changed())
        self.wait.valueChanged.connect(lambda _: self._sweep_changed())
        self.sweep_text, self.jump = note(), warning()
        self.from_present = QPushButton("Start from the present value")
        self.from_present.setObjectName("link")
        self.from_present.clicked.connect(self._from_present)
        self.sweep = QPushButton("Start sweep", toolTip="Ctrl+Enter")
        self.sweep.setObjectName("sweep")
        self.sweep.clicked.connect(self._sweep)
        self.progress = QProgressBar(textVisible=False, maximum=1000)
        sweep.box.addWidget(self.ramps)
        sweep.box.addWidget(add, 0, Qt.AlignmentFlag.AlignLeft)
        times = QHBoxLayout()
        for label, box in (("Time", self.time), ("Wait first", self.wait)):
            times.addWidget(QLabel(label))
            times.addWidget(box, 1)
        sweep.box.addLayout(times)
        for widget in (self.sweep_text, self.jump, self.from_present, self.sweep, self.progress):
            sweep.box.addWidget(widget)
        self.sweep_fields = (self.ramps, add, self.time, self.wait)

        self.controls = inner = QWidget()
        column = QVBoxLayout(inner)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        for card in (data, time_log, sweep):
            column.addWidget(card)
        column.addStretch()
        scroll = QScrollArea(widgetResizable=True, minimumWidth=345)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(inner)
        inner.setAutoFillBackground(False)
        scroll.viewport().setAutoFillBackground(False)
        return scroll

    def _values(self) -> QWidget:
        values = Card("Now")
        help = QLabel("?", alignment=Qt.AlignmentFlag.AlignCenter)
        help.setObjectName("help")
        help.setFixedSize(18, 18)
        help.setToolTip("Click: top plot\nCtrl+click: bottom plot\nShift: add to the curves there")
        values.bar.addWidget(help)
        values.bar.addStretch()
        self.parameters = table("Parameter", "Value")
        self.parameters.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.parameters.cellClicked.connect(lambda row, _: self._plot(self.parameters.item(row, 0).text()))
        self.levels = table("")
        self.levels.setSelectionBehavior(self.levels.SelectionBehavior.SelectItems)
        self.levels.cellClicked.connect(self._plot_level)
        values.box.addWidget(self.parameters)
        values.box.addWidget(self.levels, 1)
        self.details = table("", "")
        self.details.horizontalHeader().hide()
        self.details.setSelectionMode(self.details.SelectionMode.NoSelection)
        self.details.setWordWrap(True)
        self.events = QPlainTextEdit(readOnly=True, maximumBlockCount=500)
        tabs = QTabWidget()
        tabs.addTab(self.details, "Lock-in")
        tabs.addTab(self.events, "Events")
        lower = Card("")
        lower.box.addWidget(tabs)
        side = QSplitter(Qt.Orientation.Vertical, minimumWidth=290)
        side.setHandleWidth(10)
        side.addWidget(values)
        side.addWidget(lower)
        side.setSizes([480, 360])
        return side

    def _form(self, card: Card) -> QFormLayout:
        form = QFormLayout()
        form.setSpacing(6)
        card.box.addLayout(form)
        return form

    # -- actions -----------------------------------------------------------

    def _open_connections(self) -> None:
        self.connections.show()
        self.connections.raise_()

    def _switch_theme(self) -> None:
        self.dark = not self.dark
        self.layout_settings.setValue("dark", self.dark)
        self._set_theme()

    def _set_theme(self) -> None:
        theme = DARK if self.dark else LIGHT
        app = QApplication.instance()
        app.styleHints().setColorScheme(Qt.ColorScheme.Dark if self.dark else Qt.ColorScheme.Light)
        app.setPalette(palette(theme))
        app.setStyleSheet(sheet(theme))
        self.time_plot.set_theme(theme)
        self.sweep_plot.set_theme(theme)
        self.theme_button.setText("\u2600\ufe0e" if self.dark else "\u263e\ufe0e")  # sun, moon
        self.theme_button.setToolTip("Light mode" if self.dark else "Dark mode")

    def _browse(self) -> bool:
        folder = QFileDialog.getExistingDirectory(self, "Folder for the data", self.folder.text())
        if folder:
            self.folder.setText(str(Path(folder)))
            self._edited("folder", self.folder.text())
        return bool(folder)

    def _typed(self, name: str, field: QLineEdit) -> None:
        """Send a text, but only if the user changed it: a script may have set another meanwhile."""
        if field.isModified():
            field.setModified(False)
            self._edited(name, field.text().strip())

    def _enlarge_comments(self) -> None:
        before = self.comments.toPlainText()
        dialog = LargeText("Comments", before, self)

        def done() -> None:
            if (text := dialog.text.toPlainText()) != before:
                self.comments.setPlainText(text)
                self._edited("comments", text)

        dialog.accepted.connect(done)
        dialog.open()

    def _comments_left(self) -> None:
        if self.comments.document().isModified():
            self.comments.document().setModified(False)
            self._edited("comments", self.comments.toPlainText())

    def _edited(self, name: str, value) -> None:
        if self.status and self.status["settings"][name] != value:
            self._ask("configure", quiet=True, **{name: value})

    def _save_fields_and(self, method: str, **params) -> None:
        """Send what is in the fields, then the command. Asks for the folder if there is none."""
        if not self.folder.text().strip() and not self._browse():
            return
        self.interval.interpretText()  # sends what is typed
        self.busy = True
        self._enable()
        self.link.ask("configure",
                      lambda _result, error: self._answered(method, error) if error else self._ask(method, **params),
                      folder=self.folder.text().strip(), name=self.name.text().strip(),
                      comments=self.comments.toPlainText())
        for text in (self.folder, self.name, self.comments.document()):
            text.setModified(False)

    def _record(self) -> None:
        if self.recording:
            self._ask("stop_recording")
        else:
            self._save_fields_and("start_recording")

    def _sweep(self) -> None:
        if self.sweeping:
            self._ask("stop_sweep")
            return
        try:
            config = self._sweep_config()
        except ValueError:
            QMessageBox.warning(self, "The sweep did not start", TABLE_HELP)
            return
        self.sweep_edited.stop()
        self._save_fields_and("start_sweep", config=config)

    def _sweep_config(self) -> dict:
        return {"sweepTime": self.time.value(), "initialWaitTime": self.wait.value(), "returnToStart": False,
                "sweepChannels": self.ramps.channels()}

    def _sweep_changed(self) -> None:
        self.sweep_edited.start()
        self._describe_sweep()

    def _send_sweep(self) -> None:
        """Let the app know the sweep that is set, for runs and the next start. One that is not
        complete yet is refused, which *Start sweep* would tell."""
        self.sweep_edited.stop()
        try:
            config = self._sweep_config()
        except ValueError:
            return
        if self.status and config != self.status["settings"]["sweep"]:
            self.link.ask("set_sweep_config", config=config)

    def _from_present(self) -> None:
        for channel, start, *_ in self.ramps.rows:
            level = self.rows.last(f"AO{channel.value()}")
            if level == level:
                start.setValue(level)

    def _plot(self, name: str) -> None:
        keys, modifier = QApplication.keyboardModifiers(), Qt.KeyboardModifier
        self.time_plot.show_column(name, place=int(bool(keys & modifier.ControlModifier)),
                                   add=bool(keys & modifier.ShiftModifier))

    def _plot_level(self, row: int, column: int) -> None:
        item = self.levels.item(row, column)
        if item and (name := item.data(Qt.ItemDataRole.UserRole)):
            self._plot(name)

    def _rewire(self, change: dict) -> None:
        def answered(_result, error: str) -> None:
            if error:
                for dialog in self.plot_settings:
                    dialog.wiring.reset()
                self._answered("configure", error)

        self.link.ask("configure", answered, wiring=change)

    def _ask(self, method: str, quiet: bool = False, **params) -> None:
        if not quiet:
            self.busy = True
            self._enable()
        self.link.ask(method, lambda _result, error: self._answered(method, error), **params)

    def _answered(self, method: str, error: str) -> None:
        self.busy = False
        if self._closing:
            self._closing = False
            if not error:
                self.recording = False
                self.close()
                return
        self._enable()
        if error:
            what = {"start_recording": "Recording did not start", "stop_recording": "Recording did not stop",
                    "start_sweep": "The sweep did not start", "stop_sweep": "The sweep did not stop"}.get(method, "That did not work")
            QMessageBox.warning(self, what, error[:1].upper() + error[1:])

    # -- from the recorder -------------------------------------------------

    def _connected(self) -> None:
        self.up = True

    def _lost(self, reason: str) -> None:
        self.up = False
        self.lockin_chip.setIcon(dot(RED))
        self.lockin_chip.setText("Recorder not running")
        self.lockin_chip.setToolTip(reason)
        self._enable()

    def _show(self, status: dict) -> None:
        self.status = status
        state, settings = status["state"], status["settings"]
        if status["id"] != self._id:
            self._id = status["id"]
            self.rows = self.time_plot.rows = Rows()
            self.time_plot.pause.setChecked(False)
            self.events.clear()
        self.rows.units = {p["name"]: p["unit"] for p in status["columns"]}
        self.rows.wiring = wiring.with_excitation(settings["wiring"], state["lockin"])
        for row in status["rows"]:
            self.rows.add({**row, **wiring.amplitudes(state["lockin"])})
        for dialog in self.plot_settings:
            dialog.wiring.update_from(status)
        for text in status["events"]:
            stamp, _, message = text.partition(" ")
            self.events.appendPlainText(f"{stamp[11:19]}  {message}")
        self.recording, self.sweeping = state["recording"], state["sweep"]["running"]
        self._show_settings(settings, status["default_name"])
        self._show_health(state)
        self.held = status["held"]
        self._show_call()
        self._show_values(status["columns"], status["values"], bool(status["rows"]))
        self._show_progress(state)
        self._show_details(state)
        self.time_plot.show_recording(state["since"], self.recording)
        self.sweep_plot.update_from(status)
        self.connections.update_from(status)
        self._enable()

    def _called(self, client: str, method: str) -> None:
        self._call = client, method, time.monotonic()

    def _show_call(self) -> None:
        """What another program last asked for, while it is recent or its sweep runs."""
        client, method, at = self._call or ("", "", 0.0)
        ago = time.monotonic() - at
        shown = client and (ago < CALL_SHOWN or (self.sweeping and method in ("start_sweep", "sweep_output")))
        self.call_label.setText(f"Controlled by {client}: {method}, {ago:.0f} s ago" if shown else "")

    def _show_settings(self, settings: dict, default_name: str) -> None:
        """Follow the settings, which scripts can change too, but not in a field with unsent changes."""
        self.name.setPlaceholderText(default_name)
        for name, typing, put in (
                ("folder", self.folder.isModified(), self.folder.setText),
                ("name", self.name.isModified(), self.name.setText),
                ("comments", self.comments.document().isModified(), self.comments.setPlainText),
                ("interval", self.interval.lineEdit().isModified(), self._show_interval),
                ("sweep", self.sweep_edited.isActive(), self._show_sweep)):
            if settings[name] != self._shown_settings.get(name) and not typing:
                put(settings[name])
                self._shown_settings[name] = settings[name]
        self.folder.setToolTip(settings["folder"])
        if settings["refresh"] != self._shown_settings.get("refresh"):
            self._shown_settings["refresh"] = settings["refresh"]
            box = self.time_plot.refresh_every
            shown = next((text for text, value in REFRESH.items() if value == settings["refresh"]), None)
            if shown is None:  # set by a script
                shown = f"{settings['refresh']:g} s"
                REFRESH[shown] = settings["refresh"]
                box.addItem(shown)
            box.setCurrentText(shown)

    def _show_interval(self, seconds: float) -> None:
        self.interval.blockSignals(True)  # what the box rounds it to is not the user's change
        self.interval.setValue(seconds)
        self.interval.blockSignals(False)

    def _show_sweep(self, config: dict) -> None:
        try:
            if {**config, "returnToStart": False} == self._sweep_config():
                return
        except ValueError:
            pass
        self.ramps.show_channels(config["sweepChannels"])
        self.time.setValue(config["sweepTime"])
        self.wait.setValue(config["initialWaitTime"])
        self.sweep_edited.stop()  # these are not the user's changes

    def _show_details(self, state: dict) -> None:
        """What the lock-in does, and what becomes of its samples."""
        lockin, interval = state["lockin"], self.status["settings"]["interval"]
        rows = []
        if lockin["connected"] and "fs" in lockin:
            fs, fs_out, samples = lockin["fs"], lockin["fs_out"], lockin["samples"]
            rows += [("Input rate", f"{si(fs, 'S/s')} per channel"),
                     ("Buffer", f"{samples:g} samples, {si(samples / fs, 's')}"),
                     ("Output rate", f"{si(fs_out, 'S/s')}, 1 per {fs / fs_out:.0f} inputs" if fs_out else "–"),
                     ("Stream", f"{lockin['message_rate']:.1f} messages/s, {lockin['missed']} missed")]
            averaged = state["samples_per_row"] if self.recording else round((fs_out or 0) * interval)
            rows.append(("Each saved row", f"mean of {'' if self.recording else 'about '}{averaged} samples"))
        if state["path"]:
            rows.append(("File", si(state["file_size"], "B") + (
                f", written {max(time.time() - state['saved_at'], 0):.0f} s ago" if state["saved_at"] else "")))
        for r in lockin.get("references", []):
            rows.append((f"Reference {r['number']}", f"{si(r['frequency'], 'Hz')}, TC {si(r['tc'], 's')}, "
                                                     f"order {r['order']:g}, {r['phase']:g}°"))
        for o in lockin.get("outputs", []):
            rows.append((f"AO{o['number']}", f"{si(o['amplitude'], 'V')} {o['function']}, {si(o['frequency'], 'Hz')}, "
                                             f"DC {si(o['offset'], 'V')}"))
        self.details.setRowCount(len(rows))
        for i, texts in enumerate(rows):
            for j, text in enumerate(texts):
                item = self.details.item(i, j)
                if item is None:
                    self.details.setItem(i, j, item := QTableWidgetItem())
                item.setText(text)
                item.setToolTip(text)

    def _show_health(self, state: dict) -> None:
        lockin = state["lockin"]
        if not lockin["connected"]:
            color, text = RED if lockin["error"] else AMBER, "not connected" if lockin["error"] else "connecting"
        elif lockin["state"] == "idle":
            color, text = AMBER, "idle"
        elif not lockin["receiving"]:
            color, text = AMBER, "no data"
        else:
            color, text = GREEN, "sweeping" if lockin["state"] == "sweeping" else "running"
        self.lockin_chip.setIcon(dot(color))
        self.lockin_chip.setText(f"Lock-in {text}")
        self.lockin_chip.setToolTip(lockin["error"] or f"{lockin['address']}, version {lockin['version']}")
        self.start_lockin.setVisible(lockin["connected"] and lockin["state"] == "idle")
        entries = state["instruments"]
        while len(self.instrument_chips) < len(entries):
            self.instrument_chips.append(chip := self._chip("", AMBER, ""))
            self.chips.addWidget(chip)
        while len(self.instrument_chips) > len(entries):
            self.instrument_chips.pop().deleteLater()
        for chip, entry in zip(self.instrument_chips, entries, strict=False):
            color, text = health(entry)
            chip.setIcon(dot(color))
            chip.setText(entry["name"])
            chip.setToolTip(text)

    def _show_values(self, parameters: list[dict], values: dict, new_row: bool) -> None:
        rows = [(RED if p["error"] else GREEN if p["value"] is not None else AMBER,
                 (p["name"], p["error"] or si(p["value"], p["unit"]))) for p in parameters]
        rows += [(BLUE, (name, f"{si(value) if isinstance(value, (int, float)) else value}  (set)"))
                 for name, value in values.items()]
        self.parameters.setVisible(bool(rows))
        show(self.parameters, rows)
        rows = min(len(rows), 8)
        self.parameters.setFixedHeight(self.parameters.horizontalHeader().height() + 4
                                       + rows * self.parameters.verticalHeader().defaultSectionSize())
        if not new_row:
            return
        self.time_plot.refresh()
        self._describe_sweep()
        names = [n for n in self.rows.columns if LEVEL.match(n) and self.rows.last(n) == self.rows.last(n)]
        order = {"AO": 0, "AO AC": 1, "AI": 2, "X": 3, "Y": 4}
        kinds = sorted({_split(n)[0] for n in names}, key=lambda k: (k[2:] if " ref" in k else "", order[k.partition(" ref")[0]]))
        channels = sorted({_split(n)[1] for n in names})
        if self.levels.columnCount() != len(kinds) + 1:
            self.levels.setColumnCount(len(kinds) + 1)
        self.levels.setHorizontalHeaderLabels(["", *(DC.get(k, k) for k in kinds)])
        for i in range(len(kinds) + 1):
            self.levels.horizontalHeader().setSectionResizeMode(
                i, QHeaderView.ResizeMode.Stretch if i else QHeaderView.ResizeMode.ResizeToContents)
        self.levels.setRowCount(len(channels))
        for i, channel in enumerate(channels):
            self._cell(i, 0, str(channel), None)
        for name in names:
            kind, channel = _split(name)
            self._cell(channels.index(channel), kinds.index(kind) + 1, si(self.rows.last(name), "V", 3), name)

    def _cell(self, row: int, column: int, text: str, name: str | None) -> None:
        item = self.levels.item(row, column)
        if item is None:
            self.levels.setItem(row, column, item := QTableWidgetItem())
        item.setText(text)
        item.setData(Qt.ItemDataRole.UserRole, name)

    def _show_progress(self, state: dict) -> None:
        if self.recording:
            self.record_text.setText(f"{duration(time.time() - state['since'])}, {state['rows']} rows"
                                     + (f"\n{Path(state['path']).name}" if state["path"] else ""))
        elif not state["lockin"]["connected"]:
            self.record_text.setText("Waiting for the lock-in")
            self.sweep_text.setText("Waiting for the lock-in")
        elif state["path"]:
            self.record_text.setText(f"Last: {Path(state['path']).name}, {state['rows']} rows")
        else:
            self.record_text.setText("Not recording")
        sweep = state["sweep"]
        self.progress.setVisible(self.sweeping)
        if self.sweeping:
            total = sweep["config"]["sweepTime"] + sweep["config"]["initialWaitTime"] + 0.5
            self.progress.setValue(int(1000 * min(sweep["elapsed"] / total, 1)))
            self.sweep_text.setText("Stopping, saving what was swept" if sweep["stopping"]
                                    else f"{max(total - sweep['elapsed'], 0):.0f} s left")

    def _describe_sweep(self) -> None:
        """The rate and points of the sweep, and the outputs that will jump."""
        try:
            channels = self.ramps.channels()
        except ValueError:
            self.sweep_text.setText(TABLE_HELP)
            return
        jumps = []
        for ramp in channels:
            level = self.rows.last(f"AO{ramp['Channel']}")
            if abs(level - ramp["Start"]) > 1e-3:
                jumps.append(f"AO{ramp['Channel']} jumps from {si(level, 'V')} to {si(ramp['Start'], 'V')}")
        self.jump.setText("\n".join(jumps))
        self.jump.setVisible(bool(jumps) and not self.sweeping)
        self.from_present.setVisible(bool(jumps) and not self.sweeping)
        if self.sweeping:
            return
        first, seconds = channels[0], self.time.value()
        if first["Pattern"] != "Ramp /":  # the speed changes along the way
            self.sweep_text.setText(first["Pattern"])
            return
        span = abs(first["End"] - first["Start"])
        tip = ""
        text = f"{si(span / seconds, 'V')}/s" if span else "Start and end are the same"
        rate = self.status["state"]["lockin"]["fs_out"] if self.status else None
        if rate and span:
            points = max(int(rate * seconds), 1)
            text += f", {points} points, {si(span / points, 'V')} apart"
            if delay := max((r["tc"] * r["order"] for r in self.status["state"]["lockin"].get("references", [])),
                            default=0):
                tip = f"The filter delays X and Y by {si(delay, 's')}, {si(delay * span / seconds, 'V')} of the ramp"
        self.sweep_text.setText(text)
        self.sweep_text.setToolTip(tip)

    def _enable(self) -> None:
        for widget in (self.controls, self.start_lockin, self.time_plot.refresh_every,
                       *(dialog.wiring for dialog in self.plot_settings)):
            widget.setEnabled(not self.held)
        ready = self.up and not self.busy and bool(self.status and self.status["state"]["lockin"]["connected"])
        self.record.setText("Stop recording" if self.recording else "Start recording")
        for button, active in ((self.record, self.recording), (self.sweep, self.sweeping)):
            if button.property("active") != active:
                button.setProperty("active", active)
                button.style().polish(button)
        self.record.setEnabled(ready or (self.up and not self.busy and self.recording))
        self.sweep.setText("Stop sweep" if self.sweeping else "Start sweep")
        self.sweep.setEnabled(self.up and not self.busy and not self.status["state"]["sweep"]["stopping"]
                              if self.sweeping else ready)
        for field in self.sweep_fields:
            field.setEnabled(not self.sweeping)
        for field in (self.folder, self.name, self.comments):
            field.setToolTip(field.toolTip() if not self.recording else "Changes apply to the next file")

    # -- closing -----------------------------------------------------------

    def closeEvent(self, event) -> None:
        self.layout_settings.setValue("geometry", self.saveGeometry())
        self.layout_settings.setValue("plots", json.dumps([c.choices() for c in (self.time_plot, self.sweep_plot)]))
        if (self.recording or self.sweeping) and not self._closing:
            box = QMessageBox(QMessageBox.Icon.Question, "Still recording" if self.recording else "Still sweeping",
                              "Keep going in the background?", parent=self)
            keep = box.addButton("Keep going", QMessageBox.ButtonRole.AcceptRole)
            stop = box.addButton("Stop recording", QMessageBox.ButtonRole.DestructiveRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(keep)
            stop.setVisible(self.recording)
            stop.setEnabled(self.up and not self.held and not self.sweeping and not self.busy)
            box.exec()
            if box.clickedButton() is stop:
                self._closing = True
                self._ask("stop_recording")
            if box.clickedButton() is not keep:
                event.ignore()
                return
        elif self.up and not self.recording and not self.sweeping:
            self.link.ask("quit")
        if self.sweep_edited.isActive():
            self._send_sweep()
        self.link.finish()
        self.link.wait(5000)
        self.connections.close()
        event.accept()


def _split(name: str) -> tuple[str, int]:
    """"X2" -> ("X", 2), "X2.Ref3" -> ("X ref 3", 2), "AO2 AC" -> ("AO AC", 2)"""
    if name.endswith(" AC"):
        return "AO AC", int(name[2:-3])
    base, _, ref = name.partition(".Ref")
    kind = base.rstrip("0123456789")
    return kind + (f" ref {ref}" if ref else ""), int(base[len(kind):])


def prepare(app: QApplication) -> None:
    pg.setConfigOptions(antialias=True)
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("icon.ico"))))
    app.setStyle("Fusion")


def run(port: int, sim: bool) -> None:
    logging.basicConfig(level=logging.WARNING)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    prepare(app)
    window = Window(port, sim=sim)
    window.show()
    sys.exit(app.exec())
