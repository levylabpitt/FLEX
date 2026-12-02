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
        self.owners: dict[str, str] = {}  # part -> the composite it belongs to
        self.log = get_logger(f"station.{self.name}")
        for inst_name, inst in (instruments or {}).items():
            self.add_instrument(inst, inst_name)

    @classmethod
    def load(cls, config: FlexConfig | str | Path | None = None) -> Station:
        """Build every [instruments.*] entry, parts before the composites that use
        them. One that fails (unplugged, misconfigured) is recorded in ``failed``
        instead of taking the rest offline; a composite whose part failed fails too."""
        cfg = config if isinstance(config, FlexConfig) else load_config(config)
        if not cfg.instruments:
            raise ValueError("No [instruments.*] defined in the active configuration")
        station = cls(config=cfg)
        if listening(cfg.server.port):
            station.log.warning(
                "This PC's station server is already running: these are second connections "
                "to its instruments, outside the run lease. Use flex.open_station() instead.")
        for name in _build_order(cfg):
            spec = cfg.instruments[name]
            try:
                parts = {} if spec.simulate else station._parts(name, spec.uses)
                instrument = spec.build(name, parts)
            except Exception as e:
                station.log.error("Instrument '%s' failed to load: %s", name, e)
                station.failed[name] = str(e)
                continue
            station.add_instrument(instrument, name)
        return station

    def _parts(self, name: str, uses: dict[str, str]) -> dict[str, Instrument]:
        parts = {}
        for slot, target in uses.items():
            if target in self.failed:
                raise RuntimeError(f"its {slot} '{target}' failed to load ({self.failed[target]})")
            if target not in self.instruments:
                raise KeyError(f"its {slot} '{target}' is not an instrument of this station")
            if target in self.owners:
                raise ValueError(f"its {slot} '{target}' is already part of '{self.owners[target]}'")
            parts[slot] = self.instruments[target]
        return parts

    def add_instrument(self, instrument: Instrument, name: str | None = None) -> Instrument:
        """Add an instrument. A composite's parts must be added before it; parts it
        made itself (a simulated composite's) stay private to it."""
        name = name or instrument.name
        if name in self.instruments:
            raise ValueError(f"Station already has an instrument '{name}'")
        names = {id(inst): n for n, inst in self.instruments.items()}
        for part in instrument.components.values():
            part_name = names.get(id(part))
            if part_name is None:
                continue  # private to the composite
            if part_name in self.owners:
                raise ValueError(f"'{part_name}' is already part of '{self.owners[part_name]}'")
            self.owners[part_name] = name
        self.instruments[name] = instrument
        instrument.events = self.events
        for part in instrument.components.values():  # private parts report on the bus too
            if isinstance(part, Instrument) and part.events is None:
                part.events = self.events
        self.log.info("Instrument added: %s (%s)", name, type(instrument).__name__)
        return instrument

    def owner(self, name: str) -> str | None:
        """The composite that ``name`` is part of, at the top of any nesting."""
        top = None
        while name in self.owners:
            name = top = self.owners[name]
        return top

    def parts(self, name: str) -> list[str]:
        """``name`` and every instrument it is built from, owner first."""
        out = [name]
        for part, owner in self.owners.items():
            if owner == name:
                out += self.parts(part)
        return out

    def order(self) -> list[str]:
        """Every instrument, composites before their parts: the order to make safe and close."""
        tops = [n for n in self.instruments if n not in self.owners]
        return [n for top in tops for n in self.parts(top)]

    def snapshot(self, *, read: bool = False) -> dict[str, Any]:
        return {name: inst.snapshot(read=read) for name, inst in self.instruments.items()}

    def safe(self) -> None:
        """Put every instrument in its safe state; failures are raised together at the end."""
        failures = []
        for name in self.order():  # a composite first: it knows how to stop its parts together
            inst = self.instruments[name]
            try:
                inst.make_safe()
            except Exception as e:
                failures.append(str(e))
        if failures:
            raise RuntimeError("; ".join(failures))

    def close(self) -> None:
        for name in self.order():
            inst = self.instruments[name]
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


def _build_order(cfg: FlexConfig) -> list[str]:
    """Instrument names with every composite after the parts it uses. A part that
    is not configured, or a cycle, is left for the build to report."""
    done: list[str] = []
    seen: set[str] = set()

    def visit(name: str, path: tuple[str, ...]) -> None:
        if name in seen or name in path or name not in cfg.instruments:
            return
        spec = cfg.instruments[name]
        if not spec.simulate:
            for target in spec.uses.values():
                visit(target, (*path, name))
        seen.add(name)
        done.append(name)

    for name in cfg.instruments:
        visit(name, ())
    return done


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
