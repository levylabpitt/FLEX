"""The shaper's hardware, held by the instrument: an SLM, a spectrometer and the calibration.

:class:`Hardware` is the state behind :class:`~flex_pulse_shaper.instrument.PulseShaper`:
averaged spectra with LC settling and background subtraction, per-stripe binning,
tracked SLM levels and voltage modes, shapes through the active calibration, and
HIGH/4095 references. Either part may be absent (``None``) while an app connects
its hardware one piece at a time.

The parts are anything with the methods of :class:`Spectrometer` and :class:`SLM`:
FLEX's drivers for the real ones (``flex_drivers.aseq``, ``flex_drivers.jenoptik``),
or the simulator's (:mod:`flex_pulse_shaper.sim`). Code outside the instrument uses
:class:`flex_pulse_shaper.rig.Rig` instead.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Protocol, runtime_checkable

import numpy as np

from . import paths
from .dualmask import N_PIXELS, PixelMap, StripeCalibration, shape_to_levels

SETTLE_S = 0.3  # LC response margin after changing the SLM


@runtime_checkable
class Spectrometer(Protocol):
    """What the shaper needs from a spectrometer."""

    exposure_ms: float

    @property
    def wavelength(self) -> np.ndarray: ...
    def get_spectrum(self) -> tuple[np.ndarray, np.ndarray]: ...
    def get_raw_frame(self) -> np.ndarray: ...
    def close(self) -> None: ...


@runtime_checkable
class SLM(Protocol):
    """What the shaper needs from a dual-mask SLM."""

    guid: str

    def init(self) -> None: ...
    def set_levels(self, levels_a, levels_b) -> None: ...
    def set_high_voltage(self, display: str, high: bool = True) -> None: ...
    def is_high_voltage(self, display: str) -> bool: ...
    def temperature(self, sensor: str = "A") -> float: ...
    def version(self) -> dict: ...
    def close(self) -> None: ...


def load_calibration(folder: Path | None = None) -> tuple[PixelMap | None, StripeCalibration | None]:
    """The active stripe map and phase calibration, if there are any."""
    folder = folder or paths.calibration_dir()
    pm, cal = folder / paths.PIXELMAP, folder / paths.phase_file("LO")
    return (PixelMap.load(pm) if pm.exists() else None,
            StripeCalibration.load(cal) if cal.exists() else None)


def stripe_bins(wl: np.ndarray, pixelmap: PixelMap) -> list[np.ndarray]:
    """Spectrometer-pixel masks for each SLM stripe."""
    swl = pixelmap.wavelength()
    half = np.maximum(0.5 * np.abs(np.gradient(swl)), 0.25)
    return [np.abs(wl - swl[j]) <= half[j] for j in range(N_PIXELS)]


def bin_per_stripe(s: np.ndarray, bins: list[np.ndarray]) -> np.ndarray:
    return np.array([s[b].mean() if b.any() else 0.0 for b in bins])


class Hardware:
    def __init__(self, spec=None, slm=None, pixelmap: PixelMap | None = None,
                 cal: StripeCalibration | None = None):
        self.spec = spec
        self.slm = slm
        self.pixelmap = pixelmap
        self.cal = cal
        self.dark: np.ndarray | None = None  # optional extra background (on top of the CCD dark level)
        self.levels_a = np.zeros(N_PIXELS, dtype=np.uint16)
        self.levels_b = np.zeros(N_PIXELS, dtype=np.uint16)
        self.high = {"A": False, "B": False}
        self._bins_key = None
        self._bins = None

    # -- spectrometer ------------------------------------------------------------

    @property
    def wavelength(self) -> np.ndarray:
        return self.spec.wavelength

    def spectrum(self, avg: int = 1, settle: bool = False) -> np.ndarray:
        """Averaged dark-subtracted spectrum. ``settle``: wait for the LC and flush one frame."""
        if settle:
            time.sleep(SETTLE_S)
            self.spec.get_raw_frame()
        s = np.mean([self.spec.get_spectrum()[1] for _ in range(max(1, avg))], axis=0)
        return s - self.dark if self.dark is not None else s

    def stripe_bins(self) -> list[np.ndarray]:
        """Spectrometer-pixel masks for each SLM stripe (needs a pixel map)."""
        key = (tuple(self.pixelmap.coeffs), id(self.spec))
        if self._bins_key != key:
            self._bins = stripe_bins(self.wavelength, self.pixelmap)
            self._bins_key = key
        return self._bins

    def per_stripe(self, s: np.ndarray) -> np.ndarray:
        return bin_per_stripe(s, self.stripe_bins())

    # -- SLM -----------------------------------------------------------------------

    def set_levels(self, a, b) -> None:
        a = np.broadcast_to(np.asarray(a), (N_PIXELS,)).astype(np.uint16)
        b = np.broadcast_to(np.asarray(b), (N_PIXELS,)).astype(np.uint16)
        self.slm.set_levels(a, b)
        self.levels_a, self.levels_b = a.copy(), b.copy()

    def set_mode(self, mask: str, high: bool) -> None:
        self.slm.set_high_voltage(mask, high)
        self.high[mask] = bool(high)

    def init_slm(self) -> None:
        self.slm.init()
        self.levels_a[:] = 0
        self.levels_b[:] = 0
        self.high = {"A": False, "B": False}

    def apply_shape(self, amplitude, phase) -> tuple[np.ndarray, np.ndarray]:
        """Amplitude (0..1) + phase (rad) per stripe through the active calibration."""
        if self.cal is None or self.pixelmap is None:
            raise RuntimeError("no calibration loaded")
        for m in "AB":
            mode_high = self.cal.meta.get("mode", "LO") == "HI"
            if self.high[m] != mode_high:
                self.set_mode(m, mode_high)
        la, lb = shape_to_levels(np.clip(amplitude, 0, 1), phase, self.pixelmap, self.cal)
        self.set_levels(la, lb)
        return la, lb

    def set_pixelmap(self, pixelmap: PixelMap, path: Path | None = None) -> None:
        self.pixelmap = pixelmap
        self._bins_key = None

    def set_calibration(self, cal: StripeCalibration, path: Path | None = None) -> None:
        self.cal = cal

    def reference_hi(self, avg: int = 3) -> np.ndarray:
        """Spectrum with both masks HIGH/4095 (nearly inactive, T ~ 1); restores the modes after."""
        prev = dict(self.high)
        for m in "AB":
            self.set_mode(m, True)
        self.set_levels(4095, 4095)
        s = self.spectrum(avg, settle=True)
        for m in "AB":
            self.set_mode(m, prev[m])
        return s


def connect_spectrometer(sim_world=None, exposure_ms: float = 1.5):
    """The real spectrometer, or the simulator's when given its ``sim_world``."""
    if sim_world is not None:
        from .sim import SimSpectrometer

        return SimSpectrometer(sim_world, exposure_ms=exposure_ms)
    from flex_drivers.aseq import ASEQSpectrometer

    return ASEQSpectrometer("spectrometer", exposure_ms=exposure_ms)


def connect_slm(sim_world=None, initialize: bool = True, guid: str = ""):
    """The real SLM, or the simulator's when given its ``sim_world``."""
    if sim_world is not None:
        from .sim import SimSLM

        return SimSLM(sim_world, initialize=initialize)
    from flex_drivers.jenoptik import JenoptikSLM

    return JenoptikSLM("slm", guid=guid, initialize=initialize)
