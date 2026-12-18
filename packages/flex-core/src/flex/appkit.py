"""Helpers for apps: programs built around one of FLEX's instruments.

An app's program talks to its instrument object, and does not care whether
that object is local (the program opened the hardware itself) or a proxy for
the instrument a FLEX station holds: both have the same operations. Picking
one is :func:`open_instrument`::

    instrument, station = open_instrument(PulseShaper, local=lambda: PulseShaper.simulated("shaper"))

When this PC's station has an instrument of that class, the program gets the
station's (and must never open the hardware itself); otherwise it gets the
local one.

A station can also *release* an instrument, so that a program opens the hardware
itself while FLEX keeps it listed, and *acquire* it again afterwards.
:func:`flex_status` tells a program which is the case (for a badge in its
window), :func:`release_from_flex` and :func:`return_to_flex` do the handover.
"""

from __future__ import annotations

import socket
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


def _local_address(address: str) -> tuple[str, str] | None:
    """(address, token) of the station to ask, or None when this PC's is not running."""
    from urllib.parse import urlsplit

    cfg = load_config()
    if address:
        parts = urlsplit(address)
        local = parts.hostname in ("127.0.0.1", "localhost", "::1") and parts.port == cfg.server.port
        return address, cfg.server.token if local else ""  # this PC's token never goes elsewhere
    if not listening(cfg.server.port):
        return None
    return f"tcp://127.0.0.1:{cfg.server.port}", cfg.server.token


def _ask(address: str, token: str, method: str, client: str, timeout: float, **params: Any) -> Any:
    from flex.protocols.zmq import ZMQInstrument

    link = ZMQInstrument("appkit", address, timeout=timeout)
    try:
        auth = {"auth": token} if token else {}
        return link.call(method, {**params, **auth, "client": client or f"app on {socket.gethostname()}"})
    finally:
        link.close()


def flex_status(cls: type | str, address: str = "", *, client: str = "", timeout: float = 1.0) -> dict[str, Any]:
    """Whether FLEX has an instrument of class ``cls``, cheaply enough to poll for a badge:

    ``{"state", "station", "instrument", "since", "lease"}``, where ``state`` is
    ``"held"`` (FLEX has it connected), ``"released"`` (listed, closed for a program to
    use: ``since`` when), ``"absent"`` (FLEX runs, without one) or ``"off"`` (no station
    answers). Never raises: a station that does not answer is ``"off"``.
    """
    wanted = class_path(cls)
    off = {"state": "off", "station": None, "instrument": None, "since": None, "lease": None}
    try:
        target = _local_address(address)
        if target is None:
            return off
        info = _ask(*target, "describe", client, timeout)
    except Exception:
        return off
    base = {"station": info.get("station"), "lease": info.get("lease"), "since": None}
    for name, entry in info.get("instruments", {}).items():
        if entry.get("class") == wanted:
            return {**base, "state": "held", "instrument": name}
    for name, entry in (info.get("released") or {}).items():
        for part, path in entry.get("classes", {}).items():
            if path == wanted:
                return {**base, "state": "released", "instrument": part, "released_as": name,
                        "since": entry.get("since")}
    return {**base, "state": "absent", "instrument": None}


def release_from_flex(cls: type | str, address: str = "", *, client: str = "",
                      timeout: float = 30.0) -> str | None:
    """Ask FLEX to release its instrument of class ``cls`` so this program can open the
    hardware. Returns its name, or None when FLEX does not hold one. Raises when FLEX
    refuses (a run holds the station; it is part of a composite)."""
    status = flex_status(cls, address, client=client)
    if status["state"] != "held":
        return None
    target = _local_address(address)
    if target is None:
        return None
    _ask(*target, "release", client, timeout, instrument=status["instrument"])
    return status["instrument"]


def return_to_flex(name: str, address: str = "", *, client: str = "", timeout: float = 60.0) -> list[str]:
    """Ask FLEX to connect instrument ``name`` again, once this program has closed the
    hardware. Returns the names connected ([] if FLEX is not running)."""
    target = _local_address(address)
    if target is None:
        return []
    return _ask(*target, "acquire", client, timeout, instrument=name)
