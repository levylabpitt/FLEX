"""A hardware-free instrument for tests, docs, and dry runs."""

from __future__ import annotations

import math
import random
import time
from collections.abc import Callable
from typing import Any

from flex.instrument.base import Instrument
from flex.instrument.parameter import Enum, Numbers, Parameter
from flex.instrument.rules import limits, read


class SimulatedInstrument(Instrument):
    """Behaves like a text-protocol instrument, without hardware.

    ``replies`` maps a command to its response — either a fixed string or a
    callable receiving the full command. Unmatched queries are echoed back.
    Every command sent is recorded in :attr:`sent` for assertions in tests.

    For quick experiments, :meth:`add_sim_parameter` creates a settable,
    readable in-memory parameter::

        sim = SimulatedInstrument("sim")
        gate = sim.add_sim_parameter("gate", initial=0.0, unit="V")
        gate(0.5); gate()   # -> 0.5
    """

    def __init__(self, name: str = "sim", replies: dict[str, str | Callable[[str], str]] | None = None):
        super().__init__(name)
        self.replies = replies or {}
        self.sent: list[str] = []
        self.values: dict[str, Any] = {}
        self._address = "sim://" + name

    def write(self, cmd: str) -> None:
        self.sent.append(cmd)

    def query(self, cmd: str) -> str:
        self.sent.append(cmd)
        reply = self.replies.get(cmd, cmd)
        return reply(cmd) if callable(reply) else reply

    def idn(self) -> dict[str, str | None]:
        return {"vendor": "FLEX", "model": "SimulatedInstrument", "serial": self.name, "firmware": "0"}

    def add_sim_parameter(self, name: str, *, initial: Any = 0.0, unit: str = "", vals=None) -> Parameter:
        """An in-memory parameter backed by :attr:`values` (no protocol traffic)."""
        self.values[name] = initial
        return self.add_parameter(
            name,
            getter=lambda: self.values[name],
            setter=lambda v: self.values.__setitem__(name, v),
            unit=unit,
            vals=vals,
        )


class DemoSource(SimulatedInstrument):
    """A made-up source-measure unit with a detector, for trying FLEX without
    hardware: ``driver = "flex.instrument.simulated:DemoSource"`` in flex.toml.

    It has what a real driver has: parameters with units and limits, operations
    that read and that write, and a safe state. The readings are computed.
    """

    def __init__(self, name: str = "demo", address: str = "", **kwargs: Any):
        super().__init__(name, **kwargs)
        self._address = address or f"sim://{name}"
        self._started = time.monotonic()
        self.voltage = self.add_sim_parameter("voltage", unit="V", vals=Numbers(-10, 10))
        self.output = self.add_sim_parameter("output", initial="off", vals=Enum("on", "off"))
        self.current = self.add_parameter("current", getter=self._current, unit="A",
                                          doc="Current through a 1 kOhm load")
        self.temperature = self.add_parameter("temperature", getter=self._temperature, unit="K")
        self.spectrum = self.add_parameter("spectrum", getter=self._spectrum,
                                           doc="Detector trace, 200 points")

    def _current(self) -> float:
        if self.values["output"] != "on":
            return 0.0
        return self.values["voltage"] / 1e3 * (1 + random.gauss(0, 0.002))

    def _temperature(self) -> float:
        return 4.2 + 0.05 * math.sin((time.monotonic() - self._started) / 20) + random.gauss(0, 0.004)

    def _spectrum(self) -> list[float]:
        centre = 100 + 30 * math.sin((time.monotonic() - self._started) / 15)
        height = 0.2 + abs(self.values["voltage"]) / 10
        return [height * math.exp(-((i - centre) / 12) ** 2) + random.gauss(0, 0.01) for i in range(200)]

    @limits(target=(-10, 10), rate=(0.01, 5))
    def ramp(self, target: float, rate: float = 1.0) -> None:
        """Ramp the voltage to ``target`` volts at ``rate`` volts per second."""
        start = self.values["voltage"]
        steps = max(1, int(abs(target - start) / rate * 10))
        for i in range(1, steps + 1):
            self.voltage(start + (target - start) * i / steps)
            time.sleep(0.1)

    @read
    def measure_iv(self, points: int = 11) -> dict[str, list[float]]:
        """The current at ``points`` voltages between 0 and the present voltage."""
        top = self.values["voltage"]
        volts = [top * i / max(points - 1, 1) for i in range(points)]
        return {"voltage": volts, "current": [v / 1e3 for v in volts]}

    def reset(self) -> None:
        """Output off and voltage to zero."""
        self.safe()

    def safe(self) -> None:
        self.output("off")
        self.voltage(0.0)
