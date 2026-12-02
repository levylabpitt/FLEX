"""Templates for `flex new driver`, `flex new package` and `flex new app`.

The generated code is meant to be read and edited, so it is written out in
full rather than generated from clever helpers. Every template runs as
generated: a new driver passes its own test on its simulation, and a new app
starts on its simulation.
"""

from __future__ import annotations

import re
from pathlib import Path
from string import Template

# -- drivers ----------------------------------------------------------------------

#: protocol -> (base class, constructor arguments, how they are passed to the base)
_PROTOCOLS = {
    "visa": ("VISAInstrument", 'resource: str = "GPIB0::1::INSTR"', "resource"),
    "tcp": ("TCPInstrument", 'host: str = "localhost", port: int = 5025', "host, port"),
    "serial": ("SerialInstrument", 'port: str = "COM1"', "port"),
    "zmq": ("ZMQInstrument", 'address: str = "tcp://localhost:29170"', "address"),
}

# Text protocols (VISA, TCP, serial): commands sent with write/query.
_TEXT_PARTS = {
    "voltage": '''        self.voltage = self.add_parameter(
            "voltage", get_cmd="SOUR:VOLT?", set_cmd="SOUR:VOLT {}",
            get_parser=float, unit="V", vals=Numbers(-VOLTAGE_MAX, VOLTAGE_MAX),
            doc="Output voltage",
        )''',
    "measure": 'return float(self.query("MEAS:CURR?"))',
    "transport": '''    def write(self, cmd: str) -> None:
        """Remember a setting: "SOUR:VOLT 1.5" is read back by "SOUR:VOLT?"."""
        key, _, value = cmd.partition(" ")
        self._memory[key + "?"] = value

    def query(self, cmd: str) -> str:
        return self._memory.get(cmd, "0")''',
}

# JSON-RPC over ZMQ (LevyLab Instrument-Framework apps): verbs sent with call.
_ZMQ_PARTS = {
    "voltage": '''        self.voltage = self.add_parameter(
            "voltage",
            getter=lambda: float(self.call("getVoltage")),
            setter=lambda v: self.call("setVoltage", {"Voltage": v}),
            unit="V", vals=Numbers(-VOLTAGE_MAX, VOLTAGE_MAX), doc="Output voltage",
        )''',
    "measure": 'return float(self.call("getCurrent"))',
    "transport": '''    def call(self, method: str, params=None, *, timeout=None):
        """Remember a setting: "setVoltage" is read back by "getVoltage"."""
        if method.startswith("set"):
            self._memory["get" + method[3:]] = next(iter(params.values())) if params else None
            return None
        return self._memory.get(method, 0.0)''',
}

_DRIVER = Template('''"""FLEX driver for $name.

The commands below are examples; replace them with the instrument's own. The
shape stays: parameters for what is swept, logged or plotted, operations for
the rest, a read mark on operations that change nothing, limits on anything
that reaches the sample, and a safe state.
"""

from __future__ import annotations

from flex.instrument import Instrument, Numbers, limits, read
from flex.protocols import $base

#: The largest output voltage this driver will ever send (V).
VOLTAGE_MAX = 10.0


class $name($base):
    def __init__(self, name: str = "$lower", $init_args, **kwargs):
        super().__init__(name, $forward, **kwargs)
        self._setup()

    def _setup(self) -> None:
        """Parameters: shared by the driver and its simulation."""
$voltage

    @limits(volts=(-VOLTAGE_MAX, VOLTAGE_MAX), step=(0.001, 1.0))
    def ramp(self, volts: float, step: float = 0.1) -> None:
        """Step the output to ``volts``, at most ``step`` volts at a time."""
        start = self.voltage()
        steps = max(1, int(abs(volts - start) / step))
        for i in range(1, steps + 1):
            self.voltage(start + (volts - start) * i / steps)

    @read
    def measure_current(self) -> float:
        """The measured current (A)."""
        $measure

    def safe(self) -> None:
        """Output to zero: what the station applies when a run fails or is aborted."""
        self.voltage(0.0)

    @classmethod
    def simulated(cls, name: str = "$lower", **options) -> $name:
        """This driver on a memory instead of the hardware, for ``simulate = true``
        and for tests: the same parameters, operations and limits."""
        return Simulated$name(name)


class Simulated$name($name):
    """$name with the transport replaced by a memory of the last settings."""

    def __init__(self, name: str = "$lower"):
        Instrument.__init__(self, name)  # no connection
        self._memory: dict = {}
        self._setup()

$transport

    def idn(self) -> dict:
        """Identification of the simulation."""
        return {"vendor": None, "model": "Simulated $name", "serial": None, "firmware": None}

    def close(self) -> None:
        """Nothing to release."""
''')

_DRIVER_TEST = Template('''"""Tests for the $name driver, on its simulation: no hardware needed."""

import pytest
from $lower import $name

from flex.testing import check_driver_class


def test_it_keeps_the_instrument_contract():
    check_driver_class($name)


def test_ramp_reaches_the_target_and_safe_returns_to_zero():
    dev = $name.simulated()
    dev.ramp(1.5, step=0.5)
    assert dev.voltage() == pytest.approx(1.5)
    dev.make_safe()
    assert dev.voltage() == pytest.approx(0.0)
    dev.close()


def test_limits_refuse_before_anything_is_sent():
    dev = $name.simulated()
    with pytest.raises(ValueError):
        dev.ramp(100.0)
    with pytest.raises(ValueError):
        dev.voltage(100.0)
    assert dev.voltage() == pytest.approx(0.0)
    dev.close()
''')


def driver_template(name: str, protocol: str) -> str:
    if protocol not in _PROTOCOLS:
        raise ValueError(f"Unknown protocol '{protocol}'. Choose from: {', '.join(_PROTOCOLS)}")
    base, init_args, forward = _PROTOCOLS[protocol]
    parts = _ZMQ_PARTS if protocol == "zmq" else _TEXT_PARTS
    return _DRIVER.substitute(name=name, base=base, lower=name.lower(), init_args=init_args,
                              forward=forward, **parts)


def driver_test_template(name: str) -> str:
    return _DRIVER_TEST.substitute(name=name, lower=name.lower())


# -- driver packages --------------------------------------------------------------

_PYPROJECT = """[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "{name}"
version = "0.1.0"
description = "FLEX drivers for {label}"
requires-python = ">=3.11"
dependencies = ["flex-core"]

[tool.hatch.build.targets.wheel]
packages = ["src/{module}"]
"""

_PKG_INIT = '''"""FLEX drivers for {label}. Name them in flex.toml as driver = "{module}.<file>:<Class>"."""
'''


def create_package(name: str, out: Path) -> Path:
    module = name.replace("-", "_")
    label = name.removeprefix("flex-drivers-").removeprefix("flex-")
    root = out / name
    src = root / "src" / module
    src.mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pyproject.toml").write_text(
        _PYPROJECT.format(name=name, module=module, label=label), encoding="utf-8"
    )
    (src / "__init__.py").write_text(
        _PKG_INIT.format(label=label, module=module), encoding="utf-8"
    )
    (src / "py.typed").touch()
    return root


# -- apps -----------------------------------------------------------------------------


def app_names(name: str) -> dict[str, str]:
    """Every spelling of an app's name, from "pulse-shaper", "flex-pulse-shaper" or
    "Pulse Shaper": folder and package ``flex-pulse-shaper``, module
    ``flex_pulse_shaper``, class ``PulseShaper``, title "Pulse shaper"."""
    words = [w for w in re.split(r"[^A-Za-z0-9]+", name.strip()) if w]
    if words and words[0].lower() == "flex":
        words = words[1:]
    if not words:
        raise ValueError(f"'{name}' is not a usable app name")
    if not words[0][0].isalpha():
        raise ValueError(f"'{name}': an app name must start with a letter")
    slug = "-".join(w.lower() for w in words)
    short = slug.replace("-", "_")
    return {
        "slug": slug,
        "package": f"flex-{slug}",
        "module": f"flex_{short}",
        "short": short,
        "cls": "".join(w[:1].upper() + w[1:].lower() for w in words),
        "title": " ".join(words).capitalize(),
    }


_APP_PYPROJECT = Template('''[project]
name = "$package"
version = "0.1.0"
description = "$title: a desktop app, and a FLEX instrument"
readme = "README.md"
requires-python = ">=3.11"
dependencies = [
    "flex-core",
    "pyside6-essentials>=6.6",
]

# the desktop app, without a console window
[project.gui-scripts]
$package = "$module.gui:main"

# what FLEX finds once this package is installed: the instrument for flex.toml ...
[project.entry-points."flex.drivers"]
$short = "$module.instrument:$cls"

# ... and the app, for FLEX's tray menu, `flex apps` and `flex shortcuts --app $slug`
[project.entry-points."flex.apps"]
$slug = "$module:APP"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/$module"]
''')

_APP_INIT = Template('''"""$title: a FLEX app.

The instrument is :class:`$module.instrument.$cls`. The desktop app
(``$package``, or ``python -m $module``) talks to it, locally or through a
FLEX station; see :mod:`$module.gui`.
"""

#: How FLEX lists and starts this app (the ``flex.apps`` entry point).
APP = {
    "title": "$title",
    "description": "$title control",
    "module": "$module",  # started as `pythonw -m $module`
    "guide": "guide.md",  # for AI agents: how to use the instrument (served by flex-mcp)
}
''')

_APP_MAIN = Template('''"""``python -m $module``: the desktop app (same options as ``$package``)."""

from $module.gui import main

main()
''')

_APP_INSTRUMENT = Template('''"""$title as a FLEX instrument.

In a station's flex.toml, built from the station's own instrument::

    [instruments.device]
    driver = "..."                      # the hardware's driver

    [instruments.$short]
    driver = "$short"
    uses = { device = "device" }

or with no hardware at all::

    [instruments.$short]
    driver = "$short"
    simulate = true

Every operation takes and returns plain data (numbers, lists, dicts), so it
works the same on the object itself and through a station. The app's window
only ever calls these operations; that is what lets it run on either.
"""

from __future__ import annotations

from typing import Any

from flex.instrument import Instrument, Numbers, limits, local, read

#: The largest output the instrument will ever send (V).
OUTPUT_MAX = 5.0


class $cls(Instrument):
    """$title: an instrument built from its hardware part.

    The part (``device``) needs ``set_output(volts)``, ``read_signal()`` and
    ``close()``. Replace these with what your hardware offers.
    """

    #: The parts it is built from. None: any object with the methods above.
    uses = {"device": None}

    def __init__(self, name: str = "$short", *, device: Any = None, **kwargs: Any):
        super().__init__(name, **kwargs)
        self.use(device=device)
        self._output = 0.0
        self._own_parts = False  # True for parts this object opened itself
        self.add_parameter("output", getter=lambda: self._output, setter=self.set_output,
                           unit="V", vals=Numbers(-OUTPUT_MAX, OUTPUT_MAX), doc="Output voltage")

    @classmethod
    def simulated(cls, name: str = "$short", **options: Any) -> $cls:
        """$title with a simulated part, for ``simulate = true``, the app's ``--sim`` and tests."""
        from $module.sim import SimDevice

        instrument = cls(name, device=SimDevice(), **options)
        instrument._own_parts = True
        return instrument

    @read
    @limits(avg=(1, 1000))
    def measure(self, avg: int = 1) -> dict[str, float]:
        """The signal, averaged ``avg`` times, and the present output."""
        device = self._device()
        signal = sum(device.read_signal() for _ in range(int(avg))) / int(avg)
        return {"signal": float(signal), "output": self._output}

    @limits(volts=(-OUTPUT_MAX, OUTPUT_MAX))
    def set_output(self, volts: float) -> None:
        """Set the output (V)."""
        self._device().set_output(float(volts))
        self._output = float(volts)

    def safe(self) -> None:
        """Output to zero: what the station applies when a run fails or is aborted."""
        if "device" in self.components:
            self.set_output(0.0)

    @local
    def attach(self, device: Any = None) -> None:
        """Use ``device`` from now on (None: disconnect). For the app when it opens the
        hardware itself; a station builds the instrument with its parts instead."""
        self.use(device=device)
        self._own_parts = device is not None
        self._output = 0.0

    def close(self) -> None:
        if self._own_parts:  # a station closes the parts it built
            for part in self.components.values():
                part.close()

    def _device(self) -> Any:
        device = self.components.get("device")
        if device is None:
            raise RuntimeError("no hardware connected: connect it in the app, or start with --sim")
        return device
''')

_APP_SIM = Template('''"""A stand-in for $title's hardware: no device needed."""

from __future__ import annotations

import random


class SimDevice:
    """The signal follows the output, with a little noise."""

    def __init__(self, gain: float = 2.0, noise: float = 0.01):
        self.gain, self.noise = gain, noise
        self.output = 0.0

    def set_output(self, volts: float) -> None:
        self.output = float(volts)

    def read_signal(self) -> float:
        return self.gain * self.output + random.gauss(0.0, self.noise)

    def close(self) -> None:
        """Nothing to release."""
''')

_APP_GUI = Template('''"""The $title window.

It is given an instrument object and only ever calls its operations. The
object is either the instrument itself (the app opened the hardware, or a
simulation) or the FLEX station's, when FLEX runs this instrument: both have
the same operations, so the window does not need to know which. Through a
station, the station's rules apply: while a run controls it, changes from
here are refused and shown in the status line.

Calls are made from the window's thread, which is fine for short operations.
Run anything that takes more than a moment in a worker thread.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QApplication,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from flex.appkit import open_instrument
from $module.instrument import OUTPUT_MAX, $cls

TITLE = "$title"
CLIENT = "$title app"  # how this app is listed among a station's clients


def connect_hardware() -> Any:
    """Open the hardware and return it (an object with the methods ``$cls``'s
    part needs), or None. Write this for your device; until then the app starts
    without hardware and says so."""
    return None


class Window(QMainWindow):
    def __init__(self, instrument: Any, *, station_name: str | None = None,
                 simulated: bool = False, note: str = ""):
        super().__init__()
        self.instrument = instrument
        self.setWindowTitle(TITLE + (f" · FLEX station {station_name}" if station_name else ""))

        self.badge = QLabel(f" FLEX · {station_name} " if station_name else " SIMULATED ")
        self.badge.setStyleSheet("color: white; font-weight: 600; padding: 2px 6px; border-radius: 3px;"
                                 f"background: {'#4f9dff' if station_name else '#a26bff'};")
        self.badge.setVisible(bool(station_name) or simulated)
        self.signal = QLabel("Signal: –")
        self.output = QLabel("Output: –")

        self.target = QDoubleSpinBox()
        self.target.setRange(-10 * OUTPUT_MAX, 10 * OUTPUT_MAX)  # the instrument enforces its limits
        self.target.setDecimals(3)
        self.target.setSuffix(" V")
        self.set_button = QPushButton("Set output")
        self.set_button.clicked.connect(self.set_output)
        self.safe_button = QPushButton("Make safe")
        self.safe_button.clicked.connect(self.make_safe)
        self.status = QLabel(note)
        self.status.setWordWrap(True)

        controls = QHBoxLayout()
        for widget in (self.target, self.set_button, self.safe_button):
            controls.addWidget(widget)
        layout = QVBoxLayout()
        for widget in (self.badge, self.signal, self.output):
            layout.addWidget(widget)
        layout.addLayout(controls)
        layout.addWidget(self.status)
        layout.addStretch(1)
        body = QWidget()
        body.setLayout(layout)
        self.setCentralWidget(body)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(250)

    def refresh(self) -> None:
        try:
            reading = self.instrument.measure()
        except Exception as e:  # no hardware, the station gone: say so, keep running
            self.signal.setText(f"Signal: {e}")
            return
        self.signal.setText(f"Signal: {reading['signal']:.4g}")
        self.output.setText(f"Output: {reading['output']:.4g} V")

    def set_output(self) -> None:
        self._do(lambda: self.instrument.set_output(self.target.value()),
                 f"Output set to {self.target.value():.3f} V")

    def make_safe(self) -> None:
        self._do(self.instrument.make_safe, "Safe state requested")

    def _do(self, action, done: str) -> None:
        try:
            action()
        except Exception as e:  # a limit, a run holding the station, no hardware
            self.status.setStyleSheet("color: #d9534f;")
            self.status.setText(f"Refused: {e}")
            return
        self.status.setStyleSheet("")
        self.status.setText(done)
        self.refresh()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=f"{TITLE}: works through FLEX when FLEX runs it, "
                                                 "otherwise opens the hardware itself")
    parser.add_argument("--sim", action="store_true", help="a simulation, on its own")
    parser.add_argument("--standalone", action="store_true",
                        help="open the hardware directly, never through FLEX")
    parser.add_argument("--station", default="", help="a FLEX station on another PC, e.g. tcp://pc:29500")
    args = parser.parse_args(argv)
    app = QApplication.instance() or QApplication(sys.argv)

    station, note = None, ""
    if args.sim:
        instrument = $cls.simulated()
    else:
        def local() -> $cls:
            return $cls(device=connect_hardware())

        try:
            instrument, station = open_instrument($cls, local, address=args.station, client=CLIENT,
                                                  standalone=args.standalone)
        except (LookupError, RuntimeError, TimeoutError) as e:
            QMessageBox.critical(None, TITLE, str(e))
            sys.exit(1)
        if station is None and not instrument.components:
            note = "No hardware connected: write connect_hardware() in $module.gui, or start with --sim."

    window = Window(instrument, station_name=station.name if station else None,
                    simulated=args.sim, note=note)
    window.show()
    code = app.exec()
    if station is not None:
        station.close()
    else:
        instrument.close()
    sys.exit(code)


if __name__ == "__main__":
    main()
''')

_APP_GUIDE = Template('''# $title

<!-- A guide for AI agents, handed to them by FLEX's MCP server (its `guide`
tool) once this app is installed. Write it for a capable reader who has never
seen the setup. Replace every part below. -->

The station's $title (driver `$short`) is ... Describe in two or three
sentences what it is physically and what it can change.

## Before acting

Read the instrument first: call `measure` through `read_operation`. Say what
the agent should check before changing anything (a range, a warm-up, a
calibration), and what to tell the user when a request is out of reach.

## Translating a request

| Request | What to send |
|---|---|
| "Set the output to 1 V" | `set_output(volts=1.0)` |
| ... | ... |

Ask before guessing when a request is ambiguous. Name the units every
operation expects.

## Checking the result

Always measure after acting and report what was achieved, not only that the
run finished. Name the operation that measures it.

## Limits

- The output is limited to ±$output_max V. A value outside it is refused.
- The station's safe state sets the output to 0.
''')

_APP_README = Template('''# $package

$title: a desktop app, and a FLEX instrument. When FLEX runs the
instrument, the app works through the FLEX station instead of opening the
hardware itself, so runs, the dashboard and AI agents use the same
instrument the app shows.

## Install

From the FLEX checkout:

```powershell
pip install -e apps/$package
```

```powershell
flex shortcuts --app $slug
```

## Run

```
$package               # through FLEX if FLEX runs it, otherwise on its own
$package --sim         # a simulation, no hardware
$package --station tcp://pc:29500   # the instrument of a FLEX station on another PC
```

`--standalone` opens the hardware directly, and refuses while FLEX holds it.

## In a FLEX station

```toml
[instruments.$short]
driver = "$short"
simulate = true
```

With hardware, build it from the station's instrument for the device:

```toml
[instruments.$short]
driver = "$short"
uses = { device = "device" }
```

## Layout

```
src/$module/
  __init__.py      APP: how FLEX lists and starts the app
  __main__.py      python -m $module
  instrument.py    the FLEX instrument ($cls)
  sim.py           the simulated hardware
  gui.py           the window; connect_hardware() opens the real device
  guide.md         how AI agents should use the instrument
tests/             the instrument, a station, and the window, on the simulation
```

## Tests

```
uv run pytest apps/$package
```
''')

_APP_TEST = Template('''"""$title on its simulation: the instrument, in a station, and the window in both modes."""

import os
import time

import pytest
from $module.instrument import $cls

from flex.appkit import open_instrument
from flex.config import FlexConfig
from flex.server import StationServer
from flex.station import Station
from flex.testing import check_instrument

DRIVER = "$module.instrument:$cls"  # the entry-point name "$short" works once installed


@pytest.fixture
def instrument():
    inst = $cls.simulated()
    yield inst
    inst.close()


def test_it_keeps_the_instrument_contract(instrument):
    check_instrument(instrument)


def test_output_limits_and_safe_state(instrument):
    instrument.set_output(1.0)
    assert instrument.measure(avg=20)["signal"] == pytest.approx(2.0, abs=0.05)
    with pytest.raises(ValueError):
        instrument.set_output(100.0)
    instrument.make_safe()
    assert instrument.measure()["output"] == 0.0


def test_without_hardware_it_says_so():
    bare = $cls()
    with pytest.raises(RuntimeError, match="no hardware connected"):
        bare.measure()
    bare.make_safe()  # nothing to do, and no error


@pytest.fixture
def served():
    station = Station.load(FlexConfig.model_validate(
        {"instruments": {"$short": {"driver": DRIVER, "simulate": True}}}))
    server = StationServer(station)
    server.start()
    yield station, f"tcp://127.0.0.1:{server.port}"
    server.stop()
    station.close()


def test_through_a_station(served):
    station, address = served
    remote, client = open_instrument($cls, lambda: None, address=address)
    try:
        remote.set_output(0.5)
        assert station.instruments["$short"].measure()["output"] == 0.5
        assert remote.measure()["output"] == 0.5
    finally:
        client.close()


# -- the window, headless ------------------------------------------------------------


@pytest.fixture(scope="module")
def qt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PySide6.QtWidgets")
    return widgets.QApplication.instance() or widgets.QApplication([])


def pump(app, seconds=0.4):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def test_the_window_on_the_simulation(qt, instrument):
    from $module.gui import Window

    window = Window(instrument, simulated=True)
    window.target.setValue(1.0)
    window.set_output()
    pump(qt)
    assert "1" in window.output.text() and window.status.text().startswith("Output set")
    window.target.setValue(99.0)
    window.set_output()
    assert window.status.text().startswith("Refused")
    window.close()


def test_the_window_through_a_station(qt, served):
    from $module.gui import Window

    station, address = served
    remote, client = open_instrument($cls, lambda: None, address=address)
    window = Window(remote, station_name=client.name)
    try:
        assert window.badge.text().strip().startswith("FLEX")
        window.target.setValue(0.25)
        window.set_output()
        assert station.instruments["$short"].measure()["output"] == 0.25
        client.request("leaseAcquire", holder="run-1", token="t", ttl=30)
        window.target.setValue(0.75)
        window.set_output()
        assert "in use by run-1" in window.status.text()
        client.request("leaseRelease", token="t")
    finally:
        window.close()
        client.close()
''')

_APP_FILES = {
    "pyproject.toml": _APP_PYPROJECT,
    "README.md": _APP_README,
    "src/$module/__init__.py": _APP_INIT,
    "src/$module/__main__.py": _APP_MAIN,
    "src/$module/instrument.py": _APP_INSTRUMENT,
    "src/$module/sim.py": _APP_SIM,
    "src/$module/gui.py": _APP_GUI,
    "src/$module/guide.md": _APP_GUIDE,
    "tests/test_$short.py": _APP_TEST,
}


def create_app(name: str, out: Path) -> Path:
    """Write a complete app for ``name`` into ``out/flex-<name>``; refuses an existing folder."""
    names = {**app_names(name), "output_max": "5"}
    root = out / names["package"]
    if root.exists():
        raise FileExistsError(f"{root} already exists")
    for rel, template in _APP_FILES.items():
        path = root / Template(rel).substitute(names)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(template.substitute(names), encoding="utf-8")
    return root
