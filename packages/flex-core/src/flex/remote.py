"""``flex.remote``: an instrument another program on this PC owns and serves.

An app that owns its hardware (PiezoScanner, d-scan, the pulse shaper) serves its
instrument from its own process with :class:`flex.appkit.AppServer`, the way the
LevyLab LabVIEW apps serve the lock-in. The station then lists it as::

    [instruments.piezo]
    driver = "flex.remote"
    address = "tcp://localhost:29520"
    # instrument = "piezo"    # which of the app's instruments; its only top-level one by default

Every operation and parameter of the app's instrument appears here, so runs, the
dashboard and ELVIS use it like any other. The run lease goes along: while a run
holds this station, it also holds the app's server, so the app's own window cannot
change the instrument until the run ends; and if this station disappears without
letting go, the app's server makes the instrument safe when the lease runs out.
"""

from __future__ import annotations

import secrets
import threading
from typing import Any
from urllib.parse import urlsplit

from flex.client import RemoteInstrument, RemoteStation
from flex.instrument.rules import _ACCESS, local
from flex.protocols.zmq import ZMQInstrument
from flex.station import listening

DRIVERS: dict[str, str] = {"flex.remote": "flex.remote:RemoteApp"}

#: how this station is listed among the app's clients
CLIENT = "FLEX station"


class RemoteApp(RemoteInstrument):
    """One instrument of an app's own server (see :class:`flex.appkit.AppServer`)."""

    def __init__(self, name: str = "remote", address: str = "", *, instrument: str = "",
                 token: str = "", timeout: float = 5.0, **_: Any):
        if not address:
            raise ValueError(f"'{name}' needs the app's address, e.g. address = \"tcp://localhost:29520\"")
        parts = urlsplit(address)
        if parts.hostname in ("localhost", "127.0.0.1", "::1") and parts.port and not listening(parts.port):
            # nothing to wait for: the app is not running on this PC
            raise ConnectionError(f"no app answers at {address}: start it (it connects by itself), "
                                  "or connect it in the dashboard (Setup, Apps)")
        try:
            station = RemoteStation(address, timeout=timeout, token=token, client=CLIENT)
        except Exception as e:
            raise ConnectionError(f"no app answers at {address}: start it, then connect it again "
                                  f"in the dashboard (Setup, Apps) ({e})") from e
        info = station.describe(methods=True)
        entries = info["instruments"]
        tops = [n for n, e in entries.items() if not e.get("part_of")]
        if instrument:
            if instrument not in entries:
                station.close()
                raise KeyError(f"{info['station']} at {address} has no instrument '{instrument}' "
                               f"(it has {', '.join(entries) or 'none'})")
            remote = instrument
        elif len(tops) == 1:
            remote = tops[0]
        else:
            station.close()
            raise ValueError(f"{info['station']} at {address} serves {', '.join(tops) or 'nothing'}: "
                             f"say which with instrument = \"...\"")
        self._remote_name = remote
        self._lease_token = ""
        self._lease_lock = threading.Lock()
        # its own connection: a renewal must not wait behind a long command
        self._lease_link = ZMQInstrument("lease", address, timeout=timeout)
        self._token = token
        super().__init__(station, name, entries[remote])
        self.app = info["station"]
        self._address = address
        for method, meta in self._methods.items():  # so the station knows reads from writes
            fn = self.__dict__.get(method)
            if fn is not None:
                setattr(fn, _ACCESS, "read" if meta.get("read") else "write")

    @classmethod
    def simulated(cls, name: str = "remote", **options: Any):
        """A placeholder: to simulate an app's instrument, start the app with --sim."""
        from flex.instrument.simulated import SimulatedInstrument

        return SimulatedInstrument(name)

    def _rpc(self, rpc: str, /, **params: Any) -> Any:
        return self._station.request(rpc, instrument=self._remote_name, **params)

    @local
    def follow_lease(self, holder: str | None, ttl: float = 30.0) -> None:
        """Hold the app's server for as long as a run holds this station (called by the
        station server when the lease is taken, renewed or let go)."""
        with self._lease_lock:
            if holder:
                token = self._lease_token or secrets.token_hex(12)
                self._lease("leaseAcquire", holder=holder, token=token, ttl=ttl)
                self._lease_token = token
                self._station._auth["lease"] = token
            elif self._lease_token:
                token, self._lease_token = self._lease_token, ""
                self._station._auth.pop("lease", None)
                self._lease("leaseRelease", token=token)

    def _lease(self, method: str, **params: Any) -> Any:
        auth = {"auth": self._token} if self._token else {}
        return self._lease_link.call(method, {**params, **auth, "client": CLIENT})

    @local
    def close(self) -> None:
        try:
            self.follow_lease(None)
        except Exception:
            pass
        self._lease_link.close()
        self._station.close()

    def __repr__(self) -> str:
        return f"<RemoteApp '{self.name}' = {self.app}/{self._remote_name} @ {self.address}>"
