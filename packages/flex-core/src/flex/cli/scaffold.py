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

# how FLEX finds the app
[project.entry-points."flex.apps"]
$slug = "$module:APP"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/$module"]
''')

_APP_INIT = Template('''"""$title: a FLEX app. It opens its hardware and serves the instrument to FLEX on :data:`PORT`."""

PORT = 29540  # pick one no other app uses; events go to the next one

#: How FLEX lists and starts this app (the ``flex.apps`` entry point).
APP = {
    "title": "$title",
    "description": "$title control",
    "module": "$module",
    "guide": "guide.md",  # for AI agents
    "port": PORT,
}
''')

_APP_MAIN = Template('''"""``python -m $module``: the desktop app (same options as ``$package``)."""

from $module.gui import main

main()
''')

_APP_INSTRUMENT = Template('''"""$title as a FLEX instrument.

Every operation takes and returns plain data (numbers, lists, dicts), so it works the
same on the object and through a station.
"""

from __future__ import annotations

from typing import Any

from flex.instrument import Instrument, Numbers, limits, read

#: The largest output the instrument will ever send (V).
OUTPUT_MAX = 5.0


class $cls(Instrument):
    """$title.

    ``device`` is the hardware: ``set_output(volts)``, ``read_signal()`` and ``close()``.
    Replace these with what yours offers. None: not connected.
    """

    def __init__(self, name: str = "$short", *, device: Any = None, **kwargs: Any):
        super().__init__(name, **kwargs)
        self.device = device
        self._output = 0.0
        self.add_parameter("output", getter=lambda: self._output, setter=self.set_output,
                           unit="V", vals=Numbers(-OUTPUT_MAX, OUTPUT_MAX), doc="Output voltage")

    @classmethod
    def simulated(cls, name: str = "$short", **options: Any) -> $cls:
        """$title with a simulated device, for ``--sim`` and tests."""
        from $module.sim import SimDevice

        return cls(name, device=SimDevice(), **options)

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
        if self.device is not None:
            self.set_output(0.0)

    def close(self) -> None:
        if self.device is not None:
            self.device.close()

    def _device(self) -> Any:
        if self.device is None:
            raise RuntimeError("no hardware connected: start with --sim for a simulation")
        return self.device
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

The app opens the hardware, serves the instrument to FLEX, and the window works through
that server, so its commands queue with FLEX's and are refused while a run holds it.
Calls are made from the window's thread; run anything longer than a moment in a worker.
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

from flex.appkit import AppRunning, AppServer
from flex.gui.widgets import FlexBadge
from $module import PORT
from $module.instrument import OUTPUT_MAX, $cls

TITLE = "$title"


def connect_hardware() -> Any:
    """Open the hardware and return it (see ``$cls``), or None. Write this for your device."""
    return None


def serve(sim: bool, port: int | None = PORT) -> AppServer:
    """The instrument, opened and served to FLEX."""
    instrument = $cls.simulated() if sim else $cls(device=connect_hardware())
    return AppServer(TITLE, {"$short": instrument}, port)


class Window(QMainWindow):
    def __init__(self, server: AppServer):
        super().__init__()
        self.server = server
        self.link = server.connect(f"{TITLE} window")
        self.instrument = self.link.$short
        self.setWindowTitle(TITLE)

        self.badge = FlexBadge(server)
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
        self.status = QLabel()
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
        except Exception as e:  # no hardware: say so, keep running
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
        except Exception as e:  # a limit, a run holding the instrument, no hardware
            self.status.setStyleSheet("color: #d9534f;")
            self.status.setText(f"Refused: {e}")
            return
        self.status.setStyleSheet("")
        self.status.setText(done)
        self.refresh()

    def closeEvent(self, event) -> None:
        self.timer.stop()
        self.link.close()
        self.server.close()
        super().closeEvent(event)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=f"{TITLE}, served to FLEX")
    parser.add_argument("--sim", action="store_true", help="a simulation, no hardware")
    parser.add_argument("--headless", action="store_true", help="no window: serve until Ctrl+C")
    args = parser.parse_args(argv)
    if args.headless:
        server = serve(args.sim)
        server.wait()
        server.close()
        return
    app = QApplication.instance() or QApplication(sys.argv)
    try:
        window = Window(serve(args.sim))
    except AppRunning as e:
        QMessageBox.critical(None, TITLE, str(e))
        sys.exit(1)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
''')

_APP_GUIDE = Template('''# $title

<!-- A guide for AI agents, handed to them by FLEX's MCP server (its `guide`
tool) once this app is installed. Write it for a capable reader who has never
seen the setup. Replace every part below. -->

The station's $title is ... Describe in two or three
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

$title: a desktop app that opens its hardware and serves the instrument to FLEX.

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
$package               # the window
$package --sim         # a simulation, no hardware
$package --headless    # no window
```

## In a FLEX station

```toml
[instruments.$short]
driver = "flex.remote"
address = "tcp://localhost:29540"
```

## Layout

```
src/$module/
  __init__.py      the port, and how FLEX lists and starts the app
  __main__.py      python -m $module
  instrument.py    the FLEX instrument ($cls)
  sim.py           the simulated hardware
  gui.py           the window; connect_hardware() opens the real device
  guide.md         how AI agents should use the instrument
tests/             the instrument and the window, on the simulation
```

## Tests

```
uv run pytest apps/$package
```
''')

_APP_TEST = Template('''"""$title on its simulation: the instrument, and the window serving it."""

import os
import time

import pytest
from $module.instrument import $cls

from flex.testing import check_instrument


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


def test_the_window(qt):
    from $module.gui import Window, serve

    server = serve(sim=True, port=None)
    window = Window(server)
    run = server.connect("run 1")  # FLEX, for the app's server
    try:
        window.target.setValue(1.0)
        window.set_output()
        pump(qt)
        assert "1" in window.output.text() and window.status.text().startswith("Output set")
        assert run.$short.measure()["output"] == 1.0
        window.target.setValue(99.0)
        window.set_output()
        assert window.status.text().startswith("Refused")

        run.request("leaseAcquire", holder="run 1", token="t", ttl=30)
        window.target.setValue(0.75)
        window.set_output()
        assert "in use by run 1" in window.status.text()
        run.request("leaseRelease", token="t")
    finally:
        run.close()
        window.close()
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
