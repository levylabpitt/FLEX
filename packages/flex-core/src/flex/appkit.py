"""Helpers for apps: desktop programs that own an instrument's hardware.

An app opens its hardware and serves the instrument on a port of its own with
:class:`AppServer`, the way the LevyLab LabVIEW apps serve the lock-in. FLEX's
station lists it with the ``flex.remote`` driver (:mod:`flex.remote`). While a
run holds the station it holds the app's server too, so changes from the app's
window wait for the run. :func:`flex_link` tells a window whether FLEX is
connected.
"""

from __future__ import annotations

import threading
import time
from typing import Any
from urllib.parse import urlsplit

from flex.config import load_config
from flex.station import listening


def _ask(method: str, client: str, timeout: float, **params: Any) -> Any:
    """One request to this PC's FLEX station, or None when it is not running."""
    from flex.protocols.zmq import ZMQInstrument

    server = load_config().server
    if not listening(server.port):
        return None
    link = ZMQInstrument("appkit", f"tcp://127.0.0.1:{server.port}", timeout=timeout)
    try:
        auth = {"auth": server.token} if server.token else {}
        return link.call(method, {**params, **auth, "client": client})
    finally:
        link.close()


class AppRunning(RuntimeError):
    """The app's port is taken: the app (or something else) already runs there."""


class AppServer:
    """An app's own station server, for the instruments (name -> instrument) it opened.

    FLEX's station is asked to connect right away, if it lists this app. The app's window
    works through :meth:`connect`, so its commands queue with FLEX's and wait while a run
    holds the instrument. The server owns the instruments: :meth:`close` closes them, and
    so does a ``port`` that is taken. ``port=None`` binds a random one (tests).
    """

    def __init__(self, title: str, instruments: dict[str, Any], port: int | None):
        import zmq

        from flex.config import FlexConfig
        from flex.server import StationServer
        from flex.station import Station

        self.title = title
        self.station = Station(instruments, name=title, config=FlexConfig())
        try:
            self.server = StationServer(self.station, port=port, token="", monitor={})
        except zmq.ZMQError as e:
            self.station.close()
            raise AppRunning(f"Port {port} is taken: is {title} already running? ({e})") from e
        self.server.start()
        self.port = self.server.port
        self.address = f"tcp://127.0.0.1:{self.port}"
        if port is not None:
            threading.Thread(target=announce_to_flex, args=(port, title), daemon=True,
                             name="flex-announce").start()

    def lease(self) -> str | None:
        """Who holds the instrument (a FLEX run, through FLEX's station), or None."""
        lease = self.server._lease
        if lease and time.monotonic() <= lease["expires"]:
            return str(lease["holder"])
        return None

    def connect(self, client: str):
        """A :class:`~flex.client.RemoteStation` on this server, for the app's window."""
        from flex.client import RemoteStation

        return RemoteStation(self.address, timeout=30.0, token="", client=client)

    def wait(self) -> None:
        """Serve until Ctrl+C (an app without a window)."""
        print(f"{self.title} serving on {self.address}. Ctrl+C to stop.", flush=True)
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass

    def close(self) -> None:
        self.server.stop()
        self.station.close()


def remote_entries(port: int) -> list[str]:
    """The instruments this PC's flex.toml serves from the app on ``port`` (flex.remote)."""
    try:
        cfg = load_config()
    except Exception:
        return []
    return [name for name, spec in cfg.instruments.items()
            if spec.driver == "flex.remote" and urlsplit(spec.address).port == port]


def announce_to_flex(port: int, client: str = "app") -> list[str]:
    """Ask this PC's FLEX station to connect the instruments it serves from the app on
    ``port`` that failed to connect (the app was not running yet). Returns their names."""
    try:
        failed = (_ask("describe", client, 2.0) or {}).get("failed") or {}
        names = [name for name in remote_entries(port) if name in failed]
        for name in names:
            _ask("acquire", client, 30.0, instrument=name)
        return names
    except Exception:
        return []


def flex_link(port: int, *, client: str = "app badge", timeout: float = 1.0) -> dict[str, Any]:
    """Whether this PC's FLEX station uses the app serving on ``port``:
    ``{"state", "station", "instrument", "error"}``, where ``state`` is ``"connected"``,
    ``"failed"`` (listed, not connected: ``error`` says why), ``"absent"`` (FLEX runs
    without it) or ``"off"``. Never raises."""
    link: dict[str, Any] = {"state": "off", "station": None, "instrument": None, "error": None}
    try:
        info = _ask("describe", client, timeout)
    except Exception:
        info = None
    if info is None:
        return link
    link.update(state="absent", station=info.get("station"))
    for name, entry in info.get("instruments", {}).items():
        if entry.get("class") == "flex.remote.RemoteApp" and urlsplit(entry.get("address") or "").port == port:
            return {**link, "state": "connected", "instrument": name}
    failed = info.get("failed") or {}
    for name in remote_entries(port):
        if name in failed:
            return {**link, "state": "failed", "instrument": name, "error": failed[name]}
    return link
