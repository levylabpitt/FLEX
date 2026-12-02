"""Helpers for apps: programs built around one of FLEX's instruments.

An app's program talks to its instrument object, and does not care whether
that object is local (the program opened the hardware itself) or a proxy for
the instrument a FLEX station holds: both have the same operations. Picking
one is :func:`open_instrument`::

    instrument, station = open_instrument(PulseShaper, local=lambda: PulseShaper.simulated("shaper"))

When this PC's station has an instrument of that class, the program gets the
station's (and must never open the hardware itself); otherwise it gets the
local one.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from flex.config import load_config
from flex.station import listening


def class_path(cls: type | str) -> str:
    return cls if isinstance(cls, str) else f"{cls.__module__}.{cls.__qualname__}"


def find_on_station(cls: type | str, address: str = "", *, token: str | None = None,
                    client: str = "") -> tuple[Any, str] | None:
    """The station and the name of its first instrument of class ``cls``, or None.

    ``address``: a station on another PC (``tcp://pc:29500``); by default this PC's,
    which is only looked for when FLEX is running. The caller closes the station.
    """
    from flex.client import RemoteStation

    cfg = load_config()
    if not address:
        if not listening(cfg.server.port):
            return None
        address = f"tcp://127.0.0.1:{cfg.server.port}"
    station = RemoteStation(address, timeout=10.0, token=cfg.server.token if token is None else token,
                            client=client or "app")
    wanted = class_path(cls)
    for name, inst in station.instruments.items():
        if inst._remote_class == wanted:
            return station, name
    station.close()
    return None


def open_instrument(cls: type | str, local: Callable[[], Any], *, address: str = "",
                    client: str = "", standalone: bool = False) -> tuple[Any, Any]:
    """``(instrument, station)``: the station's instrument of class ``cls`` when FLEX
    runs one, else ``(local(), None)``.

    ``standalone`` asks for the local one; it is refused while the station holds the
    instrument, so two programs never open the same hardware.
    """
    found = find_on_station(cls, address, client=client)
    if found is None:
        if address:
            raise LookupError(f"No {class_path(cls).rpartition('.')[2]} on the FLEX station at {address}")
        return local(), None
    station, name = found
    if standalone:
        station.close()
        raise RuntimeError(f"FLEX is running '{name}', so its hardware is taken. Work through FLEX, "
                           "or quit FLEX first.")
    return station.instruments[name], station
