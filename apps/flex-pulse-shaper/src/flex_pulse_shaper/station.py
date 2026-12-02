"""Using a FLEX station's pulse shaper as if it were the hardware.

When FLEX runs on this PC with a pulse shaper in its flex.toml, the station
holds the SLM and the spectrometer. The desktop app and scripts then work
through :class:`StationRig`, which has the interface of a
:class:`~flex_pulse_shaper.rig.Rig` but sends every operation to the station's
:class:`~flex_pulse_shaper.instrument.PulseShaper`. The station's rules apply:
while a run holds the station, changes from here are refused and reads go on.

::

    from flex_pulse_shaper.station import find_station_shaper

    found = find_station_shaper()          # None if FLEX is not running one
    if found:
        station, name = found
        rig = StationRig(station.instruments[name])
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from .dualmask import N_PIXELS, PixelMap, StripeCalibration
from .rig import bin_per_stripe, stripe_bins

#: How this app is listed among the station's clients.
CLIENT = "Pulse shaper app"
_CLASS = "flex_pulse_shaper.instrument.PulseShaper"


def find_station_shaper(address: str = "", token: str | None = None) -> tuple[Any, str] | None:
    """This PC's FLEX station and the name of its pulse shaper, or None when FLEX is not
    running or has no pulse shaper. ``address``: another station, e.g. ``tcp://pc:29500``."""
    from flex.client import RemoteStation
    from flex.config import load_config
    from flex.station import listening

    cfg = load_config()
    if not address:
        if not listening(cfg.server.port):
            return None
        address = f"tcp://127.0.0.1:{cfg.server.port}"
    station = RemoteStation(address, timeout=10.0, token=cfg.server.token if token is None else token,
                            client=CLIENT)
    names = [n for n, inst in station.instruments.items() if inst._remote_class == _CLASS]
    if not names:
        station.close()
        return None
    return station, names[0]


class _Spectrometer:
    """The spectrometer as the app sees it: the station's shaper answers for it."""

    def __init__(self, rig: StationRig):
        self._rig = rig

    @property
    def exposure_ms(self) -> float:
        return float(self._rig._state()["exposure_ms"])

    @exposure_ms.setter
    def exposure_ms(self, ms: float) -> None:
        self._rig.shaper.set_exposure(float(ms))

    @property
    def serial(self) -> str | None:
        return self._rig._state()["serial"]

    def close(self) -> None:
        """Nothing to close: the station holds the spectrometer."""


class _SLM:
    """The SLM as the app sees it: the station's shaper answers for it."""

    def __init__(self, rig: StationRig):
        self._rig = rig

    @property
    def guid(self) -> str:
        return self._rig._state()["guid"]

    def temperature(self, sensor: str = "A") -> float:
        return float(self._rig._state(fresh=True)["temperatures"]["AB".index(sensor)])

    def is_high_voltage(self, display: str) -> bool:
        return bool(self._rig._state()["high"][display])

    def version(self) -> dict:
        return dict(self._rig._state()["version"])

    def close(self) -> None:
        """Nothing to close: the station holds the SLM."""


class StationRig:
    """The :class:`~flex_pulse_shaper.rig.Rig` interface on a station's pulse shaper.

    The calibration objects are kept here too, for the per-stripe binning the
    routines do locally; activating one tells the station to load the same file.
    """

    def __init__(self, shaper: Any):
        self.shaper = shaper
        self.spec = _Spectrometer(self)
        self.slm = _SLM(self)
        self._cache: dict[str, Any] | None = None
        state = self._state(fresh=True)
        self.levels_a = np.asarray(state["levels_a"], dtype=np.uint16)
        self.levels_b = np.asarray(state["levels_b"], dtype=np.uint16)
        self.high = dict(state["high"])
        files = state["calibration"]
        self.pixelmap = PixelMap.load(files["pixelmap"]) if files.get("pixelmap") else None
        self.cal = StripeCalibration.load(files["phase"]) if files.get("phase") else None
        self._dark: np.ndarray | None = None
        self._wl: np.ndarray | None = None
        self._bins_key = None
        self._bins = None

    def _state(self, fresh: bool = False) -> dict[str, Any]:
        if fresh or self._cache is None:
            self._cache = self.shaper.state()
        return self._cache

    # -- spectrometer --------------------------------------------------------------------

    @property
    def wavelength(self) -> np.ndarray:
        if self._wl is None:
            self._wl = np.asarray(self.shaper.wavelength(), dtype=float)
        return self._wl

    def spectrum(self, avg: int = 1, settle: bool = False) -> np.ndarray:
        return np.asarray(self.shaper.spectrum(int(avg), bool(settle)), dtype=float)

    @property
    def dark(self) -> np.ndarray | None:
        return self._dark

    @dark.setter
    def dark(self, counts: np.ndarray | None) -> None:
        self.shaper.set_dark(None if counts is None else np.asarray(counts, dtype=float).tolist())
        self._dark = counts

    def stripe_bins(self) -> list[np.ndarray]:
        key = tuple(self.pixelmap.coeffs)
        if self._bins_key != key:
            self._bins, self._bins_key = stripe_bins(self.wavelength, self.pixelmap), key
        return self._bins

    def per_stripe(self, s: np.ndarray) -> np.ndarray:
        return bin_per_stripe(s, self.stripe_bins())

    # -- SLM -----------------------------------------------------------------------------

    def set_levels(self, a, b) -> None:
        a = np.broadcast_to(np.asarray(a), (N_PIXELS,)).astype(np.uint16)
        b = np.broadcast_to(np.asarray(b), (N_PIXELS,)).astype(np.uint16)
        self.shaper.set_levels(a.tolist(), b.tolist())
        self.levels_a, self.levels_b = a.copy(), b.copy()
        self._cache = None

    def set_mode(self, mask: str, high: bool) -> None:
        self.shaper.set_mode(mask, bool(high))
        self.high[mask] = bool(high)
        self._cache = None

    def init_slm(self) -> None:
        self.shaper.init_slm()
        self.levels_a[:] = 0
        self.levels_b[:] = 0
        self.high = {"A": False, "B": False}
        self._cache = None

    def apply_shape(self, amplitude, phase) -> tuple[np.ndarray, np.ndarray]:
        sent = self.shaper.apply_shape(np.clip(amplitude, 0, 1).tolist(), np.asarray(phase, float).tolist())
        self.levels_a = np.asarray(sent["levels_a"], dtype=np.uint16)
        self.levels_b = np.asarray(sent["levels_b"], dtype=np.uint16)
        self.high = dict(self._state(fresh=True)["high"])
        return self.levels_a, self.levels_b

    def reference_hi(self, avg: int = 3) -> np.ndarray:
        s = np.asarray(self.shaper.reference_hi(int(avg)), dtype=float)
        self.levels_a[:] = 4095
        self.levels_b[:] = 4095
        return s

    # -- calibration ---------------------------------------------------------------------

    def set_pixelmap(self, pixelmap: PixelMap, path: Path | None = None) -> None:
        if path is not None:
            self.shaper.load_calibration(pixelmap=str(path))
        self.pixelmap = pixelmap
        self._bins_key = None

    def set_calibration(self, cal: StripeCalibration, path: Path | None = None) -> None:
        if path is not None:
            self.shaper.load_calibration(phase=str(path))
        self.cal = cal
