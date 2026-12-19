"""The pulse shaper app serves its shaper to FLEX from its own process.

The app opens the SLM and the spectrometer itself, like the LevyLab LabVIEW apps
own their hardware, and serves the shaper on :data:`PORT`. FLEX's station lists
it as::

    [instruments.shaper]
    driver = "flex.remote"
    address = "tcp://localhost:29524"

The window works through the same server, so its commands queue with FLEX's,
and while a FLEX run holds the station they wait for the run to end.

The SLM and the spectrometer stay parts of the shaper (not served on their own):
:class:`ServedShaper` adds operations to connect and disconnect them, so the
window's Connect buttons work through the server too.
"""

from __future__ import annotations

from typing import Any

from flex.appkit import AppRunning, AppServer
from flex.instrument import write

from .instrument import PulseShaper

#: commands on this port, events on the next one
PORT = 29524
NAME = "shaper"


class ServedShaper(PulseShaper):
    """The shaper as the app serves it: it opens and closes its own parts."""

    def __init__(self, name: str = NAME, *, sim: bool = False, **kwargs: Any):
        super().__init__(name, sim=sim, **kwargs)
        self._world = None

    def _sim_world(self):
        if not self.sim:
            return None
        if self._world is None:
            from .sim import SimWorld

            self._world = SimWorld()
        return self._world

    @write
    def connect_spectrometer(self, exposure_ms: float = 1.5) -> dict:
        """Open the spectrometer (again). Returns its serial number."""
        from .hardware import connect_spectrometer

        if self.hw.spec is None:
            self.attach(spectrometer=connect_spectrometer(self._sim_world(), exposure_ms))
        return {"serial": self.state()["serial"]}

    @write
    def disconnect_spectrometer(self) -> None:
        """Close the spectrometer."""
        spec = self.hw.spec
        self.attach(spectrometer=None)
        if spec is not None:
            spec.close()

    @write
    def connect_slm(self, initialize: bool = True) -> dict:
        """Open the SLM (again). ``initialize``: every stripe to 0 and LOW voltage first;
        otherwise its voltage modes are read from it. Returns its version and GUID."""
        from .hardware import connect_slm

        if self.hw.slm is None:
            self.attach(slm=connect_slm(self._sim_world(), initialize=initialize), initialize=initialize)
        st = self.state()
        return {**(st.get("version") or {}), "guid": st.get("guid")}

    @write
    def disconnect_slm(self) -> None:
        """Close the SLM (it keeps its pattern)."""
        slm = self.hw.slm
        self.attach(slm=None)
        if slm is not None:
            slm.close()

    def close(self) -> None:
        for part in list(self.components.values()):
            try:
                part.close()
            except Exception:
                pass


def serve(*, sim: bool = False, port: int | None = PORT, token: str = "") -> tuple[ServedShaper, AppServer]:
    """(shaper, server). The parts are connected afterwards, through the server (the
    window's start does it). Raises :class:`~flex.appkit.AppRunning` when the port is taken."""
    shaper = ServedShaper(NAME, sim=sim)
    try:
        server = AppServer("Pulse shaper", {NAME: shaper}, port, token=token)
    except AppRunning:
        shaper.close()
        raise
    server.announce()
    return shaper, server


__all__ = ["PORT", "NAME", "ServedShaper", "serve", "AppRunning"]
