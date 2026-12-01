"""A Station: the set of instruments wired to this PC, from flex.toml.

::

    station = flex.open_station()
    station.lockin.set_ao_dc(1, 0.5)

:func:`open_station` is the way in for scripts and notebooks. If this PC's
station server (``flex serve``) is running it connects to that, so there is
one owner of the hardware and the run lease applies; otherwise it builds the
instruments in this process with :meth:`Station.load`.
"""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

from flex.config import FlexConfig, load_config
from flex.events import EventBus
from flex.instrument import Instrument
from flex.log import get_logger


def listening(port: int) -> bool:
    """Whether something on this PC accepts connections on ``port``."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
        return True
    except OSError:
        return False


class Station:
    """A named collection of instruments sharing one event bus."""

    def __init__(self, instruments: dict[str, Instrument] | None = None, *,
                 name: str = "", config: FlexConfig | None = None):
        self.config = config or FlexConfig()
        self.name = name or self.config.lab.station or socket.gethostname()
        self.events = EventBus()
        self.instruments: dict[str, Instrument] = {}
        self.failed: dict[str, str] = {}  # name -> why it failed to load
        self.log = get_logger(f"station.{self.name}")
        for inst_name, inst in (instruments or {}).items():
            self.add_instrument(inst, inst_name)

    @classmethod
    def load(cls, config: FlexConfig | str | Path | None = None) -> Station:
        """Build every [instruments.*] entry. One that fails (unplugged, misconfigured) is
        recorded in ``failed`` instead of taking the rest offline."""
        cfg = config if isinstance(config, FlexConfig) else load_config(config)
        if not cfg.instruments:
            raise ValueError("No [instruments.*] defined in the active configuration")
        station = cls(config=cfg)
        if listening(cfg.server.port):
            station.log.warning(
                "This PC's station server is already running: these are second connections "
                "to its instruments, outside the run lease. Use flex.open_station() instead.")
        for name, spec in cfg.instruments.items():
            try:
                instrument = spec.build(name)
            except Exception as e:
                station.log.error("Instrument '%s' failed to load: %s", name, e)
                station.failed[name] = str(e)
                continue
            station.add_instrument(instrument, name)
        return station

    def add_instrument(self, instrument: Instrument, name: str | None = None) -> Instrument:
        name = name or instrument.name
        if name in self.instruments:
            raise ValueError(f"Station already has an instrument '{name}'")
        self.instruments[name] = instrument
        instrument.events = self.events
        self.log.info("Instrument added: %s (%s)", name, type(instrument).__name__)
        return instrument

    def snapshot(self, *, read: bool = False) -> dict[str, Any]:
        return {name: inst.snapshot(read=read) for name, inst in self.instruments.items()}

    def safe(self) -> None:
        """Put every instrument in its safe state; failures are raised together at the end."""
        failures = []
        for inst in self.instruments.values():
            try:
                inst.make_safe()
            except Exception as e:
                failures.append(str(e))
        if failures:
            raise RuntimeError("; ".join(failures))

    def close(self) -> None:
        for name, inst in self.instruments.items():
            try:
                inst.close()
            except Exception as e:
                self.log.warning("%s.close() failed: %s", name, e)

    def __getattr__(self, name: str) -> Instrument:
        instruments = self.__dict__.get("instruments", {})
        if name in instruments:
            return instruments[name]
        raise AttributeError(f"Station has no attribute or instrument '{name}'")

    def __dir__(self) -> list[str]:
        return [*super().__dir__(), *self.__dict__.get("instruments", {})]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def __repr__(self) -> str:
        return f"<Station '{self.name}': {', '.join(self.instruments) or 'empty'}>"


def open_station(config: FlexConfig | str | Path | None = None):
    """This PC's station: the running server's if there is one, else built here.

    Returns a :class:`~flex.client.RemoteStation` or a :class:`Station`; the
    two are used the same way.
    """
    cfg = config if isinstance(config, FlexConfig) else load_config(config)
    if listening(cfg.server.port):
        from flex.client import RemoteStation

        return RemoteStation(f"tcp://127.0.0.1:{cfg.server.port}", token=cfg.server.token)
    return Station.load(cfg)
