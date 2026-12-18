"""Use a running station server, from this PC or another.

::

    station = flex.open_station()                      # this PC's station
    station = flex.connect("tcp://bench-pc:29500", token="...")   # another PC's

    station.lockin.set_ao_dc(1, 0.5)         # any operation of the driver
    station.source.voltage(0.5)              # parameters: identical API
    station.subscribe(print)                 # live events
    station.safe()                           # everything to its safe state

Remote instruments mirror the local :class:`~flex.instrument.Instrument` API,
so sweeps and experiments run unchanged against them. Limits and the run
lease are enforced by the server, not here.
"""

from __future__ import annotations

import getpass
import json
import os
import socket
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import zmq

from flex.instrument import Instrument
from flex.log import get_logger
from flex.protocols.zmq import ZMQInstrument


class RemoteInstrument(Instrument):
    """Proxy for one instrument hosted by a station server."""

    def __init__(self, station: RemoteStation, name: str, info: dict):
        super().__init__(name)
        self._station = station
        self._remote_class = info["class"]
        self._methods = info.get("methods", {})
        self._address = f"{station.address}/{name}"
        for method, meta in self._methods.items():
            if not hasattr(type(self), method):  # keep the proxy's own idn/close/...
                setattr(self, method, self._remote_method(method, meta))
        for pname, meta in info["parameters"].items():
            getter = (lambda pn=pname: self._rpc("get", parameter=pn)) if meta["gettable"] else None
            setter = (lambda v, pn=pname: self._rpc("set", parameter=pn, value=v)) \
                if meta["settable"] else None
            param = self.add_parameter(pname, getter=getter, setter=setter,
                                       unit=meta.get("unit", ""), doc=meta.get("doc", ""))
            if pname not in self.__dict__ and not hasattr(type(self), pname):
                setattr(self, pname, param)

    def _remote_method(self, method: str, meta: dict):
        """A real method (so completion and ``?`` see it) that forwards to the driver."""

        def remote(*args: Any, **kwargs: Any) -> Any:
            return self.call(method, *args, **kwargs)

        remote.__name__ = method
        remote.__doc__ = f"{meta.get('signature', method)}\n\n{meta.get('doc', '')}".rstrip()
        return remote

    def _rpc(self, rpc: str, /, **params: Any) -> Any:
        return self._station.request(rpc, instrument=self.name, **params)

    def call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """Call an operation of the remote driver by name."""
        return self._rpc("call", method=method, args=list(args), kwargs=kwargs)

    def idn(self) -> dict:
        return self.call("idn")

    def methods(self) -> dict[str, dict[str, Any]]:
        return self._methods

    def make_safe(self) -> None:
        self._rpc("safe")

    def __getattr__(self, attr: str):
        if attr.startswith("_"):
            raise AttributeError(attr)
        return lambda *args, **kwargs: self.call(attr, *args, **kwargs)

    def __repr__(self) -> str:
        return f"<RemoteInstrument '{self.name}' ({self._remote_class}) @ {self._station.address}>"


class Subscription:
    """A background SUB thread delivering server events to a callback."""

    def __init__(self, address: str, fn: Callable[[dict], None], events: tuple[str, ...]):
        self._stop = threading.Event()
        self._address = address
        self._fn = fn
        self._events = events
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        sub = zmq.Context.instance().socket(zmq.SUB)
        sub.setsockopt(zmq.LINGER, 0)
        sub.connect(self._address)
        for event in self._events:
            sub.setsockopt_string(zmq.SUBSCRIBE, event)
        log = get_logger("client.sub")
        while not self._stop.is_set():
            if sub.poll(100, zmq.POLLIN):
                _, payload = sub.recv_multipart()
                try:
                    self._fn(json.loads(payload))
                except Exception:
                    log.exception("Event callback failed (ignored)")
        sub.close(linger=0)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)


class RemoteStation:
    """Proxies for every instrument of a running station server.

    Args:
        token: the server's ``[server] token``, when it has one.
        lease: the lease a run holds on the station (set by the runner).
        client: how this client is listed on the station; by default
            ``user@host``, or the run when a runner started the script.
    """

    def __init__(self, address: str, *, timeout: float = 5.0, token: str = "", lease: str = "",
                 client: str = ""):
        self.address = address
        self._auth = {key: value for key, value in (("auth", token), ("lease", lease)) if value}
        self._auth["client"] = client or _who()
        self._link = ZMQInstrument("link", address, timeout=timeout)
        try:
            info = self.request("describe", methods=True)
        except Exception:
            self._link.close()
            raise
        self.name: str = info["station"]
        self.failed: dict[str, str] = info.get("failed", {})
        host = urlsplit(address).hostname or "localhost"
        self._pub_address = f"tcp://{host}:{info['pub_port']}"
        self._subscriptions: list[Subscription] = []
        self.instruments = {
            name: RemoteInstrument(self, name, entry) for name, entry in info["instruments"].items()
        }
        # instruments as real attributes, so editor completion sees them
        for name, inst in self.instruments.items():
            if name not in self.__dict__ and not hasattr(type(self), name):
                setattr(self, name, inst)

    def request(self, method: str, /, **params: Any) -> Any:
        """One JSON-RPC request to the server, carrying this client's credentials."""
        return self._link.call(method, {**params, **self._auth})

    def describe(self, *, methods: bool = False) -> dict:
        """The server's live description: instruments, parameters, limits, the lease."""
        return self.request("describe", methods=methods)

    def snapshot(self, *, read: bool = False) -> dict:
        return self.request("snapshot", read=read)

    def safe(self) -> None:
        """Put every instrument in its safe state. Never refused, lease or not."""
        self.request("safe")

    def release(self, name: str) -> list[str]:
        """Close instrument ``name`` (and its parts) in the station so another program on
        that PC can open the hardware. Refused while a run holds the station. The proxy
        stays, but its requests are refused until :meth:`acquire`."""
        return self.request("release", instrument=name)

    def acquire(self, name: str) -> list[str]:
        """Connect a released instrument again from the station's flex.toml (or retry one
        that failed to load). Connect again to get a proxy for one that had none."""
        return self.request("acquire", instrument=name)

    def subscribe(self, fn: Callable[[dict], None],
                  events: tuple[str, ...] = ("parameter.update",)) -> Subscription:
        """Stream server events to ``fn(payload_dict)`` on a background thread."""
        sub = Subscription(self._pub_address, fn, events)
        self._subscriptions.append(sub)
        return sub

    def close(self) -> None:
        for sub in self._subscriptions:
            sub.stop()
        self._link.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def __repr__(self) -> str:
        return f"<RemoteStation '{self.name}': {', '.join(self.instruments) or 'empty'}>"


def _who() -> str:
    run = os.environ.get("FLEX_RUN_ID")
    if run:
        return f"run {run}"
    try:
        return f"{getpass.getuser()}@{socket.gethostname()}"
    except Exception:
        return socket.gethostname()


def connect(address: str, *, timeout: float = 5.0, token: str = "", client: str = "") -> RemoteStation:
    """Connect to a station server, e.g. ``flex.connect("tcp://bench-pc:29500", token="...")``."""
    return RemoteStation(address, timeout=timeout, token=token, client=client)
