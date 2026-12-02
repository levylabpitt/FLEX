"""The pulse shaper as the app, the routines and scripts use it.

:class:`Rig` works on the shaper instrument
(:class:`~flex_pulse_shaper.instrument.PulseShaper`), whichever one it is given:

* the app's own, when it opened the hardware itself;
* a FLEX station's, through the station, when FLEX runs the shaper.

Both have the same operations, so there is one code path. The rig only adds
what a program needs on top of them: numpy arrays instead of lists, the
per-stripe binning done locally, and the levels and voltage modes mirrored so
the display needs no request to show them.

:class:`Context` carries progress reporting and cancellation for long routines; the GUI
passes one that emits Qt signals, scripts can use the default (prints progress).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from .dualmask import N_PIXELS, PixelMap, StripeCalibration
from .hardware import bin_per_stripe, stripe_bins

__all__ = ["Cancelled", "Context", "Rig", "bin_per_stripe", "open_rig", "stripe_bins"]


class Cancelled(Exception):
    pass


@dataclass
class Context:
    """Progress + cancellation hooks for long routines."""

    on_progress: Callable[[float, str], None] | None = None
    on_data: Callable[[str, object], None] | None = None  # live partial results (name, payload)
    is_cancelled: Callable[[], bool] = lambda: False
    _last_msg: str = field(default="", repr=False)

    def progress(self, fraction: float, message: str = "") -> None:
        if self.is_cancelled():
            raise Cancelled()
        if self.on_progress:
            self.on_progress(fraction, message)
        elif message and message != self._last_msg:
            print(f"[{fraction * 100:5.1f} %] {message}")
            self._last_msg = message

    def data(self, name: str, payload) -> None:
        if self.on_data:
            self.on_data(name, payload)

    def check(self) -> None:
        if self.is_cancelled():
            raise Cancelled()


class Rig:
    """Numpy-friendly access to a pulse shaper instrument, local or a station's."""

    def __init__(self, shaper: Any):
        self.shaper = shaper
        self.pixelmap: PixelMap | None = None
        self.cal: StripeCalibration | None = None
        self._dark: np.ndarray | None = None
        self.refresh()

    def refresh(self) -> dict[str, Any]:
        """Read the shaper's state again: its parts, levels and active calibration."""
        st = self._state = self.shaper.state()
        self.levels_a = np.asarray(st["levels_a"], dtype=np.uint16)
        self.levels_b = np.asarray(st["levels_b"], dtype=np.uint16)
        self.high = dict(st["high"])
        self._wl = None
        self._bins_key = None
        coeffs = st.get("pixelmap")
        self.pixelmap = PixelMap(tuple(coeffs)) if coeffs else None
        self.cal = self._load_phase_calibration(st)
        return st

    def _load_phase_calibration(self, st: dict[str, Any]) -> StripeCalibration | None:
        path = st["calibration"].get("phase")
        if not path:
            return None
        if Path(path).is_file():  # same PC: read it here
            return StripeCalibration.load(path)
        d = self.shaper.phase_calibration()  # a station on another PC: it sends the arrays
        return StripeCalibration(np.asarray(d["levels_a"]), np.asarray(d["phi_a"]),
                                 np.asarray(d["levels_b"]), np.asarray(d["phi_b"]), d["meta"])

    def state(self, fresh: bool = True) -> dict[str, Any]:
        if fresh:
            self._state = self.shaper.state()
        return self._state

    def sync(self) -> dict[str, Any]:
        """Fresh state, with the levels and voltage modes mirrored again: someone else (a
        run, through the station) may have changed them."""
        st = self.state()
        self.levels_a = np.asarray(st["levels_a"], dtype=np.uint16)
        self.levels_b = np.asarray(st["levels_b"], dtype=np.uint16)
        self.high = dict(st["high"])
        return st

    # -- what is connected ------------------------------------------------------------

    @property
    def has_spectrometer(self) -> bool:
        return bool(self._state["spectrometer"])

    @property
    def has_slm(self) -> bool:
        return bool(self._state["slm"])

    # -- spectrometer ------------------------------------------------------------------

    @property
    def wavelength(self) -> np.ndarray:
        if self._wl is None:
            self._wl = np.asarray(self.shaper.wavelength(), dtype=float)
        return self._wl

    def spectrum(self, avg: int = 1, settle: bool = False) -> np.ndarray:
        """Averaged, background-subtracted spectrum. ``settle``: wait for the LC first."""
        return np.asarray(self.shaper.spectrum(int(avg), bool(settle)), dtype=float)

    @property
    def exposure_ms(self) -> float:
        return float(self.state()["exposure_ms"])

    @exposure_ms.setter
    def exposure_ms(self, ms: float) -> None:
        self.shaper.set_exposure(float(ms))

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

    def temperatures(self) -> tuple[float, float]:
        a, b = self.state()["temperatures"]
        return float(a), float(b)

    def set_levels(self, a, b) -> None:
        a = np.broadcast_to(np.asarray(a), (N_PIXELS,)).astype(np.uint16)
        b = np.broadcast_to(np.asarray(b), (N_PIXELS,)).astype(np.uint16)
        self.shaper.set_levels(a.tolist(), b.tolist())
        self.levels_a, self.levels_b = a.copy(), b.copy()

    def set_mode(self, mask: str, high: bool) -> None:
        self.shaper.set_mode(mask, bool(high))
        self.high[mask] = bool(high)

    def init_slm(self) -> None:
        self.shaper.init_slm()
        self.levels_a = np.zeros(N_PIXELS, dtype=np.uint16)
        self.levels_b = np.zeros(N_PIXELS, dtype=np.uint16)
        self.high = {"A": False, "B": False}

    def apply_shape(self, amplitude, phase) -> tuple[np.ndarray, np.ndarray]:
        """Amplitude (0..1) + phase (rad) per stripe through the active calibration."""
        sent = self.shaper.apply_shape(np.clip(np.asarray(amplitude, float), 0, 1).tolist(),
                                       np.asarray(phase, float).tolist())
        self.levels_a = np.asarray(sent["levels_a"], dtype=np.uint16)
        self.levels_b = np.asarray(sent["levels_b"], dtype=np.uint16)
        self.high = dict(sent["high"])
        return self.levels_a, self.levels_b

    def reference_hi(self, avg: int = 3) -> np.ndarray:
        """Spectrum with both masks HIGH/4095 (nearly inactive, T ~ 1); restores the modes after."""
        s = np.asarray(self.shaper.reference_hi(int(avg)), dtype=float)
        self.levels_a = np.full(N_PIXELS, 4095, dtype=np.uint16)
        self.levels_b = np.full(N_PIXELS, 4095, dtype=np.uint16)
        return s

    # -- calibration ------------------------------------------------------------------

    def set_pixelmap(self, pixelmap: PixelMap, path: Path | None = None) -> None:
        """Activate a stripe map. With a ``path`` from the calibration library the shaper
        loads it too; without, only this program uses it (a preview, say)."""
        if path is not None:
            self.shaper.load_calibration(pixelmap=str(path))
        self.pixelmap = pixelmap
        self._bins_key = None

    def set_calibration(self, cal: StripeCalibration, path: Path | None = None) -> None:
        if path is not None:
            self.shaper.load_calibration(phase=str(path))
        self.cal = cal


class open_rig:
    """Context manager for scripts: the shaper with the real (or simulated) hardware, on its own.

        with open_rig(sim=False, exposure_ms=1.5) as rig:
            ...

    The SLM is initialised on entry; on exit it is reset unless ``leave_on`` is True. With
    FLEX running the shaper, use the station instead (``flex.open_station().shaper``).
    """

    def __init__(self, sim: bool = False, exposure_ms: float = 1.5, load_calibration: bool = True,
                 leave_on: bool = False):
        self.sim, self.exposure_ms, self.load, self.leave_on = sim, exposure_ms, load_calibration, leave_on
        self.shaper = None
        self.rig = None

    def __enter__(self) -> Rig:
        from .hardware import connect_slm, connect_spectrometer
        from .instrument import PulseShaper

        world = None
        if self.sim:
            from .sim import SimWorld

            world = SimWorld()
        spec = connect_spectrometer(world, self.exposure_ms)
        try:
            slm = connect_slm(world)
        except Exception:
            spec.close()
            raise
        self.shaper = PulseShaper("shaper", slm=slm, spectrometer=spec, sim=self.sim)
        if not self.load:
            self.shaper.hw.pixelmap = self.shaper.hw.cal = None
        self.rig = Rig(self.shaper)
        return self.rig

    def __exit__(self, *exc) -> None:
        try:
            if not self.leave_on:
                self.rig.init_slm()
        finally:
            for part in self.shaper.components.values():
                part.close()
