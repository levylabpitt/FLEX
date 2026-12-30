"""Other instruments: a FLEX app's, any FLEX driver, any LevyLab app by its command names, or one of
FLEX's station."""

from __future__ import annotations

import inspect
import logging
import re
import threading
from collections.abc import Callable
from functools import lru_cache
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

from flex import components
from flex.client import RemoteInstrument
from flex.config import InstrumentConfig, load_config
from flex.instrument import Instrument
from flex.protocols import ZMQInstrument
from flex_lockin_recorder import PORT

ANY_APP = "any app"
STATION = "FLEX station"
CHECK_EVERY = 5.0  # s
_NOT_DRIVERS = {"flex.remote", "levylab.transport_server"}
_APP_OWNS = {"sphere.dscan": "dscan"}  # hardware that only its app can open, where the app is installed
_NOT_READING = re.compile(r"_|set|write|close|connect|disconnect|start|stop|call$|help$", re.I)
log = logging.getLogger("flex_lockin_recorder")


def values(reply: Any) -> dict[str, float | bool | str]:
    """Everything in a reply that can be recorded, by where it is: ``{"temperature": 5, "status":
    "Stable", "raw": [1, 2]}`` gives ``temperature``, ``status``, ``raw.0`` and ``raw.1``. A reply
    that is a single value has the empty name."""
    found: dict[str, float | bool | str] = {}

    def look(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                look(item, f"{path}.{key}" if path else str(key))
        elif isinstance(value, (list, tuple)):
            for i, item in enumerate(value[:64]):
                look(item, f"{path}.{i}" if path else str(i))
        elif isinstance(value, bool):
            found[path] = value
        elif value is not None:
            try:
                found[path] = float(value)
            except (TypeError, ValueError):
                found[path] = str(value)

    look(reply, "")
    return found


def pick(reply: Any, field: str | None, name: str) -> float | str:
    """The value at ``field``, true and false as 1 and 0. Without a field: the only number, or the
    one called like ``name``."""
    found = values(reply)
    if field:
        if field not in found:
            raise ValueError(f"no {field!r} in the reply {reply!r}")
        return found[field] if isinstance(found[field], str) else float(found[field])
    if len(found) == 1:
        [value] = found.values()
        return value if isinstance(value, str) else float(value)
    found = {path: value for path, value in found.items() if isinstance(value, float)}
    if len(found) == 1:
        return next(iter(found.values()))
    for path, value in found.items():
        if path.split(".")[-1].lower() == name.lower():
            return value
    if not found:
        raise ValueError(f"expected a number, got {reply!r}")
    raise ValueError(f"the reply has several numbers, choose one: {', '.join(found)}")


@lru_cache
def apps() -> dict[str, str]:
    """The installed FLEX apps, but this one: ``{"dscan": "d-scan app"}``."""
    return {name: f"{info['title']} app" for name, info in components.apps().items()
            if info["port"] not in (None, PORT)}


@lru_cache
def drivers() -> dict[str, str]:
    """What can be connected, with the default address of each."""
    found = {ANY_APP: "", STATION: f"tcp://localhost:{load_config().server.port}/"}
    ports = {name: info["port"] for name, info in components.apps().items()}
    found.update((title, f"tcp://localhost:{ports[name]}") for name, title in apps().items())
    for name in components.available("drivers"):
        if name in _NOT_DRIVERS or _APP_OWNS.get(name) in apps():
            continue
        try:
            cls = components.resolve_driver(name)
            default = list(inspect.signature(cls).parameters.values())[1].default
        except Exception:  # a driver that lacks its library does no harm until it is used
            default = ""
        found[name] = default if isinstance(default, str) else ""
    return found


class Connection:
    """An instrument that is connected, checked every few seconds and connected again on its own
    thread, so that one that is off holds nothing up."""

    def __init__(self, name: str, driver: str, address: str = "",
                 changed: Callable[[str], None] = lambda text: None):
        if _APP_OWNS.get(driver) in apps():
            driver, address = apps()[_APP_OWNS[driver]], ""
        if driver not in drivers():
            raise ValueError(f"unknown driver {driver!r}")
        if driver == ANY_APP and not address:
            raise ValueError("give the address of the app, e.g. tcp://localhost:29270")
        if driver == STATION and not urlsplit(address).path.strip("/"):
            raise ValueError("end the address with the instrument's name, e.g. tcp://localhost:29500/ppms")
        self.name, self.driver, self.address = name, driver, address
        self.ok, self.error, self.latency = False, "", None
        self._changed = changed
        self._instrument: Instrument | None = None
        self._lock = threading.RLock()  # several threads read one instrument
        self._told: bool | None = None
        self._closing, self._now = threading.Event(), threading.Event()
        threading.Thread(target=self._run, name=f"instrument {name}", daemon=True).start()

    def describe(self) -> dict:
        return {"name": self.name, "driver": self.driver, "address": self.address or drivers()[self.driver],
                "ok": self.ok, "error": self.error, "latency": self.latency}

    def check(self) -> None:
        """Check soon instead of at the next turn."""
        self._now.set()

    def _connected(self) -> Instrument:
        if self._instrument is None:
            raise ConnectionError(f"{self.name} is not connected" + (f": {self.error}" if self.error else ""))
        return self._instrument

    def call(self, function: str, args: list | dict | None = None) -> Any:
        """Read a method or parameter of the driver or, for any app, one of its commands."""
        instrument = self._connected()
        with self._lock:
            if self.driver == ANY_APP:
                if _NOT_READING.match(function):
                    raise ValueError(f"{function!r} does not read a value")
                return instrument.call(function, args)
            method = instrument.methods().get(function)
            if method is None and function in instrument.parameters:
                return instrument.parameters[function].get()
            if method is None:
                raise ValueError(f"{self.name} has no function {function!r}")
            if not method["read"]:
                raise ValueError(f"{function!r} does not read a value")
            call = getattr(instrument, function)
            return call(**args) if isinstance(args, dict) else call(*(args or []))

    def functions(self) -> list[dict]:
        """What can be read: ``[{"name", "arguments", "help"}]``, getters first."""
        instrument = self._connected()
        if self.driver == ANY_APP:
            with self._lock:
                commands = [str(entry) for entry in instrument.help() or []]
            found = [{"name": c.split()[0], "arguments": "", "help": c} for c in commands if not _NOT_READING.match(c)]
        else:
            methods = instrument.methods()
            found = [{"name": name, "arguments": m["signature"].partition("(")[2].rpartition(")")[0], "help": m["doc"]}
                     for name, m in methods.items() if m["read"] and name not in ("idn", "help")]
            found += [{"name": name, "arguments": "", "help": p.describe()["doc"]}
                      for name, p in instrument.parameters.items() if p.gettable and name not in methods]
        return sorted(found, key=lambda f: (not f["name"].lower().startswith(("get", "read")), f["name"].lower()))

    def close(self) -> None:
        self._closing.set()
        self._now.set()

    def _run(self) -> None:
        while not self._closing.is_set():
            self._now.clear()
            try:
                began = monotonic()
                if self._instrument is None:
                    self._instrument = self._open()
                else:
                    self._ping(self._instrument)
                self.latency = monotonic() - began
                self.ok, self.error = True, ""
            except Exception as e:
                self.ok, self.error = False, explain(e, self.describe()["address"])
            if self.ok != self._told and not self._closing.is_set():
                self._told = self.ok
                self._changed(f"{self.name} is connected" if self.ok else f"{self.name} does not answer: {self.error}")
            self._now.wait(CHECK_EVERY)
        try:
            if self._instrument is not None:
                self._instrument.close()
        except Exception:
            log.warning("Closing %s failed", self.name, exc_info=True)

    def _ping(self, instrument: Instrument) -> None:
        with self._lock:
            if isinstance(instrument, ZMQInstrument):
                instrument.call("ACK", timeout=2.0)
            elif isinstance(instrument, RemoteInstrument):
                instrument._station.request("ACK")

    def _open(self) -> Instrument:
        if self.driver == ANY_APP:
            return ZMQInstrument(self.name, self.address)
        if self.driver == STATION:
            station, _, instrument = self.address.rstrip("/").rpartition("/")
            return InstrumentConfig(driver="flex.remote", address=station, instrument=instrument,
                                    token=load_config().server.token).build(self.name)
        if self.driver in apps().values():
            return InstrumentConfig(driver="flex.remote", address=self.describe()["address"]).build(self.name)
        return InstrumentConfig(driver=self.driver, address=self.address).build(self.name)


def explain(error: Exception, address: str) -> str:
    return f"no answer from {address}" if isinstance(error, TimeoutError) else str(error) or repr(error)
