"""Connections (the lock-in, other instruments, what is recorded from them) and the plots' settings."""

from __future__ import annotations

import json

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from flex_lockin_recorder import wiring
from flex_lockin_recorder.connections import ANY_APP, STATION
from flex_lockin_recorder.gui.link import Link
from flex_lockin_recorder.gui.plots import Card, PlotCard
from flex_lockin_recorder.gui.style import AMBER, GREEN, RED, dot, si

UNITS = {"temperature": "K", "angle": "deg"}


def driver_label(driver: str) -> str:
    return {ANY_APP: "Any LevyLab app", STATION: "An instrument of a FLEX station"}.get(driver, driver)


def health(entry: dict) -> tuple[str, str]:
    """The colour and text for an instrument's state."""
    if entry["ok"]:
        return GREEN, f"Connected, answers in {entry['latency'] * 1000:.0f} ms"
    return (RED, entry["error"]) if entry["error"] else (AMBER, "Connecting")


class Connections(QDialog):
    def __init__(self, link: Link, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Connections")
        self.resize(820, 700)
        self.link = link
        self.status: dict | None = None

        lockin = Card("Lock-in")
        self.lockin_state = QPushButton()
        self.lockin_state.setObjectName("link")
        self.lockin_address = QLineEdit()
        apply = QPushButton("Connect")
        apply.clicked.connect(lambda: self.send("configure", lockin=self.lockin_address.text().strip()))
        self.lockin_address.returnPressed.connect(apply.click)
        row = QHBoxLayout()
        row.addWidget(QLabel("Address"))
        row.addWidget(self.lockin_address, 1)
        row.addWidget(apply)
        lockin.box.addLayout(row)
        lockin.box.addWidget(self.lockin_state)

        instruments = Card("Other instruments")
        self.instruments = table("Name", "Driver", "Address", "State")
        check = QPushButton("Check now")
        check.clicked.connect(lambda: self.send("check_instruments"))
        self.remove_instrument = QPushButton("Remove")
        self.remove_instrument.clicked.connect(lambda: self._remove("remove_instrument", self.instruments))
        add = QPushButton("Add instrument...")
        add.clicked.connect(lambda: AddInstrument(self).open())
        instruments.bar.addStretch()
        for button in (check, self.remove_instrument, add):
            instruments.bar.addWidget(button)
        instruments.box.addWidget(self.instruments)

        parameters = Card("Recorded parameters")
        self.parameters = table("Name", "Value", "Instrument", "Function", "State")
        self.remove_parameter = QPushButton("Remove")
        self.remove_parameter.clicked.connect(lambda: self._remove("remove_column", self.parameters))
        self.add_parameter = QPushButton("Add parameters...")
        self.add_parameter.clicked.connect(lambda: AddParameter(self, self.status["state"]["instruments"]).open())
        parameters.bar.addStretch()
        for button in (self.remove_parameter, self.add_parameter):
            parameters.bar.addWidget(button)
        parameters.box.addWidget(self.parameters)

        layout = QVBoxLayout(self)
        layout.addWidget(lockin)
        layout.addWidget(instruments, 1)
        layout.addWidget(parameters, 1)
        self.cards = (lockin, instruments, parameters)

    def send(self, method: str, **params) -> None:
        self.link.ask(method, self._answer, **params)

    def _answer(self, _result, error: str) -> None:
        if error:
            QMessageBox.warning(self, "That did not work", error)

    def _remove(self, method: str, rows: QTableWidget) -> None:
        if (row := rows.currentRow()) >= 0:
            self.send(method, name=rows.item(row, 0).text())

    def update_from(self, status: dict) -> None:
        first = self.status is None
        old_address = None if first else self.status["settings"]["lockin"]
        self.status = status
        state, settings = status["state"], status["settings"]
        if settings["lockin"] != old_address:
            self.lockin_address.setText(settings["lockin"])
        for card in self.cards:
            card.setEnabled(not status["held"])
        lockin = state["lockin"]
        self.lockin_state.setIcon(dot(GREEN if lockin["connected"] else RED))
        self.lockin_state.setText(f"Connected, version {lockin['version']}" if lockin["connected"]
                                  else lockin["error"] or "Connecting")
        rows = []
        for entry in state["instruments"]:
            color, text = health(entry)
            rows.append((color, (entry["name"], driver_label(entry["driver"]), entry["address"], text)))
        show(self.instruments, rows)
        rows = []
        for p in status["columns"]:
            args = ", ".join(map(str, p["args"])) if isinstance(p["args"], list) else json.dumps(p["args"] or "")[1:-1]
            field = f" → {p['field']}" if p["field"] else ""
            rows.append((RED if p["error"] else GREEN if p["value"] is not None else AMBER,
                         (p["name"], si(p["value"], p["unit"]), p["instrument"], f"{p['function']}({args}){field}",
                          p["error"] or ("OK" if p["value"] is not None else "Waiting"))))
        show(self.parameters, rows)
        self.add_parameter.setEnabled(bool(state["instruments"]))
        self.add_parameter.setToolTip("" if state["instruments"] else "Add an instrument first")
        self.remove_instrument.setEnabled(self.instruments.currentRow() >= 0)
        self.remove_parameter.setEnabled(self.parameters.currentRow() >= 0)


class AddInstrument(QDialog):
    def __init__(self, parent: Connections):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Add instrument")
        self.setMinimumWidth(470)
        self.link = parent.link
        self.defaults: dict[str, str] = {}
        self.driver, self.address, self.name = QComboBox(), QLineEdit(), QLineEdit()
        self.driver.setMaxVisibleItems(30)
        self.driver.currentIndexChanged.connect(self._driver_chosen)
        self.hint = note()
        self.error = warning()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.add = buttons.addButton("Add", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self._add)
        buttons.rejected.connect(self.reject)
        form = QFormLayout(self)
        form.addRow("Driver", self.driver)
        form.addRow("Address", self.address)
        form.addRow("Name", self.name)
        form.addRow(self.hint)
        form.addRow(self.error)
        form.addRow(buttons)
        self.link.ask("get_drivers", self._drivers)

    def _drivers(self, drivers: dict | None, error: str) -> None:
        self.error.setText(error)
        self.defaults = drivers or {}
        for driver in sorted(self.defaults, key=lambda d: (d in (ANY_APP, STATION), not d.endswith(" app"),
                                                              not d.startswith("levylab"), d)):
            self.driver.addItem(driver_label(driver), driver)

    def _driver_chosen(self) -> None:
        driver = self.driver.currentData()
        self.address.setText(self.defaults.get(driver, ""))
        self.name.setText("" if driver in (ANY_APP, STATION) else driver.rpartition(".")[2].removesuffix(" app"))
        self.address.setPlaceholderText("" if driver in (ANY_APP, STATION) else "The driver's default")
        self.hint.setText({ANY_APP: "Give the address of its ZeroMQ port",
                           STATION: "End the address with the instrument's name in FLEX"}.get(
                               driver, "Reads through the app, which must be running" if driver.endswith(" app") else ""))

    def _add(self) -> None:
        self.add.setEnabled(False)
        self.link.ask("add_instrument", self._added, name=self.name.text(), driver=self.driver.currentData(),
                      address=self.address.text())

    def _added(self, _result, error: str) -> None:
        self.add.setEnabled(True)
        self.error.setText(error)
        if not error:
            self.accept()


class AddParameter(QDialog):
    """Choose a function, read it once, and tick the values to record from what it returns."""

    def __init__(self, parent: Connections, instruments: list[dict]):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Add parameters")
        self.setMinimumWidth(600)
        self.link = parent.link
        self.instrument, self.function = QComboBox(), QComboBox()
        self.instrument.addItems([i["name"] for i in instruments])
        self.instrument.currentIndexChanged.connect(lambda _: self._load_functions())
        self.function.setEditable(True)
        self.function.setMaxVisibleItems(30)
        self.function.currentTextChanged.connect(self._function_chosen)
        self.args = QLineEdit()
        self.help = note()
        self.read = QPushButton("Read now")
        self.read.clicked.connect(self._read)
        self.values = table("Record", "Now", "Column name", "Unit")
        self.values.setEditTriggers(QAbstractItemView.EditTrigger.AllEditTriggers)
        self.values.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.values.setMinimumHeight(170)
        self.values.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.values.itemChanged.connect(lambda _: self._enable())
        self.every = QDoubleSpinBox(minimum=0.1, maximum=3600, value=1, decimals=1, suffix=" s")
        self.error = warning()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.add = buttons.addButton("Add", QDialogButtonBox.ButtonRole.AcceptRole)
        self.add.setEnabled(False)
        buttons.accepted.connect(self._add)
        buttons.rejected.connect(self.reject)
        explain = note()
        explain.setText("Double-click a name or unit to edit")
        form = QFormLayout(self)
        form.addRow("Instrument", self.instrument)
        form.addRow("Function", self.function)
        form.addRow("Arguments", self.args)
        form.addRow("", self.help)
        form.addRow("", self.read)
        form.addRow(self.values)
        form.addRow(explain)
        form.addRow("Read every", self.every)
        form.addRow(self.error)
        form.addRow(buttons)
        self.functions: dict[str, dict] = {}
        self._load_functions()

    def _load_functions(self) -> None:
        self.function.clear()
        self.link.ask("get_functions", self._functions, instrument=self.instrument.currentText())

    def _functions(self, functions: list | None, error: str) -> None:
        self.error.setText(error)
        self.functions = {f["name"]: f for f in functions or []}
        fill(self.function, list(self.functions), next(iter(self.functions), ""))

    def _function_chosen(self, name: str) -> None:
        function = self.functions.get(name, {})
        arguments = function.get("arguments", "")
        self.args.setPlaceholderText(arguments or "none")
        self.args.setText("0" if arguments.split("=")[0].split(":")[0].strip() == "channel" else "")
        self.help.setText(" ".join(function.get("help", "").split())[:300])
        self.values.setRowCount(0)
        self._enable()

    def _arguments(self) -> list | dict | None:
        """``0, "Z"`` as JSON values, or a JSON object."""
        text = self.args.text().strip()
        if not text:
            return None
        return json.loads(text) if text.startswith("{") else json.loads(f"[{text}]")

    def _request(self) -> dict | None:
        try:
            args = self._arguments()
        except ValueError:
            self.error.setText('Write the arguments separated by commas, with text in quotes: 0, "Z"')
            return None
        return {"instrument": self.instrument.currentText(), "function": self.function.currentText().strip(),
                "args": args}

    def _read(self) -> None:
        if request := self._request():
            self.read.setEnabled(False)
            self.link.ask("read_function", self._show, **request)

    def _show(self, result: dict | None, error: str) -> None:
        self.read.setEnabled(True)
        self.error.setText(error)
        found = result["values"] if result else {}
        if result and not found:
            self.error.setText(f"There is nothing to record in this reply: {result['reply']}")
        self.values.blockSignals(True)
        self.values.setRowCount(len(found))
        for row, (field, value) in enumerate(found.items()):
            name = column_name(self.function.currentText(), field)
            choice = QTableWidgetItem(field or "value")
            choice.setData(Qt.ItemDataRole.UserRole, field)
            choice.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            choice.setCheckState(Qt.CheckState.Checked if len(found) <= 8 else Qt.CheckState.Unchecked)
            now = QTableWidgetItem(str(value))
            now.setFlags(Qt.ItemFlag.ItemIsEnabled)
            unit = UNITS.get(field.split(".")[-1].lower() or name.lower(), "") if type(value) in (int, float) else ""
            for column, item in enumerate((choice, now, QTableWidgetItem(name), QTableWidgetItem(unit))):
                self.values.setItem(row, column, item)
        self.values.blockSignals(False)
        self._enable()

    def _chosen(self) -> list[dict]:
        rows = [[self.values.item(row, column) for column in range(4)] for row in range(self.values.rowCount())]
        return [{"name": name.text().strip(), "field": choice.data(Qt.ItemDataRole.UserRole),
                 "unit": unit.text().strip()}
                for choice, _, name, unit in rows if choice.checkState() == Qt.CheckState.Checked]

    def _enable(self) -> None:
        count = len(self._chosen())
        self.add.setEnabled(count > 0)
        self.add.setText(f"Add {count} parameters" if count > 1 else "Add")

    def _add(self) -> None:
        if request := self._request():
            self.add.setEnabled(False)
            self.link.ask("add_columns", self._added, **request, columns=self._chosen(), every=self.every.value())

    def _added(self, _result, error: str) -> None:
        self.add.setEnabled(True)
        self.error.setText(error)
        if not error:
            self.accept()


def column_name(function: str, field: str) -> str:
    """getMagnet, "status" -> "Magnet status"; get_temperature, "" -> "Temperature"."""
    base = function.removeprefix("get").removeprefix("read").strip("_").replace("_", " ")
    base = base[:1].upper() + base[1:]
    return base if field.lower() in ("", base.lower()) else f"{base} {field}"


class WiringCard(Card):
    """How the device is connected. The same wiring serves all plots."""

    changed = Signal(dict)

    def __init__(self):
        super().__init__("Device wiring")
        self.boxes = {name: QComboBox() for name in ("current", "plus", "minus", "excitation", "reference")}
        self.boxes["current"].setToolTip("Set the preamp's V/A as this input's gain in the lock-in")
        self.boxes["excitation"].setToolTip("Drives the device. Auto: the only active output at the reference frequency")
        self.boxes["minus"].setToolTip("None if V+ is differential")
        self.hint = note()
        self.hint.setText("Choose the excitation: no single output is at the reference frequency")
        self.hint.hide()
        form = QFormLayout()
        form.setSpacing(6)
        for label, field in (("Current input", self.boxes["current"]), ("V+ input", self.boxes["plus"]),
                             ("V\u2212 input", self.boxes["minus"]),
                             ("Reference", self.boxes["reference"]), ("Excitation output", self.boxes["excitation"])):
            form.addRow(label, field)
        self.box.addLayout(form)
        self.box.addWidget(self.hint)
        for name, box in self.boxes.items():
            box.activated.connect(lambda _, name=name, box=box: self.changed.emit({name: box.currentData()}))
        self._shown: tuple = ({}, [], [], [], "")

    def reset(self) -> None:
        """Show the wiring as it is again, after a change was refused."""
        self._shown = ({}, *self._shown[1:])

    def update_from(self, status: dict) -> None:
        lockin, wired = status["state"]["lockin"], status["settings"]["wiring"]
        inputs = sorted({int(n[2:]) for row in status["rows"][-1:] for n in row if n[:2] == "AI" and n[2:].isdigit()})
        inputs = inputs or self._shown[1]
        outputs, references = ([o["number"] for o in lockin.get(kind, [])] for kind in ("outputs", "references"))
        found = wiring.with_excitation({**wired, "excitation": None}, lockin)["excitation"]
        auto = f"Auto (AO{found})" if found else "Auto"
        if (shown := (wired, inputs, outputs, references, auto)) != self._shown:
            self._shown = shown
            for name, prefix, none, numbers in (("current", "AI", "None", inputs), ("plus", "AI", "None", inputs),
                                                ("minus", "AI", "None (differential)", inputs),
                                                ("excitation", "AO", auto, outputs), ("reference", "", None, references)):
                box = self.boxes[name]
                box.clear()
                if none:
                    box.addItem(none, None)
                for number in sorted({*numbers, *([wired[name]] if wired[name] else [])}):
                    box.addItem(f"{prefix}{number}", number)
                box.setCurrentIndex(box.findData(wired[name]))
        self.hint.setVisible(wired["current"] is not None and not found and not wired["excitation"])


class PlotSettings(QDialog):
    """What a plot card shows. Changes apply at once."""

    def __init__(self, card: PlotCard, title: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(380)
        self.wiring = WiringCard()
        plots = Card("Plots")
        plots.box.addWidget(card.options)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.close)
        layout = QVBoxLayout(self)
        for widget in (plots, self.wiring, buttons):
            layout.addWidget(widget)
        card.gear.clicked.connect(self._open)

    def _open(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()


class LargeText(QDialog):
    """A larger box for a text."""

    def __init__(self, title: str, text: str, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(title)
        self.resize(560, 360)
        self.text = QPlainTextEdit(text)
        self.text.moveCursor(QTextCursor.MoveOperation.End)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.text)
        layout.addWidget(buttons)


def note() -> QLabel:
    label = QLabel(wordWrap=True)
    label.setObjectName("muted")
    return label


def warning() -> QLabel:
    label = QLabel(wordWrap=True)
    label.setObjectName("warning")
    return label


def table(*headers: str) -> QTableWidget:
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.verticalHeader().hide()
    widget.verticalHeader().setDefaultSectionSize(25)
    widget.setShowGrid(False)
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    widget.horizontalHeader().setStretchLastSection(True)
    return widget


def show(widget: QTableWidget, rows: list[tuple[str, tuple[str, ...]]]) -> None:
    """Fill a table, a coloured dot before each row, without losing the selection."""
    if widget.rowCount() != len(rows):
        widget.setRowCount(len(rows))
    for i, (color, texts) in enumerate(rows):
        for j, text in enumerate(texts):
            item = widget.item(i, j)
            if item is None:
                widget.setItem(i, j, item := QTableWidgetItem())
            if item.text() != text:
                item.setText(text)
                item.setToolTip(text)
            if j == 0:
                item.setIcon(dot(color))

def fill(box: QComboBox, items: list[str], default: str) -> None:
    """Replace the choices, keeping the present one if it is still there."""
    if items == [box.itemText(i) for i in range(box.count())]:
        return
    chosen = box.currentText()
    box.clear()
    box.addItems(items)
    box.setCurrentText(chosen if chosen in items else default)
