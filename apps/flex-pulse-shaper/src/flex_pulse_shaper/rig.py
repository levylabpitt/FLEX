"""The shaper instrument as the app and the routines use it.

:class:`Rig` adds what a program needs on top of the operations: numpy arrays instead
of lists, per-stripe binning, and the levels and voltage modes mirrored for display.
:class:`Context` carries progress and cancellation for long routines.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from .dualmask import N_PIXELS, PixelMap, StripeCalibration
from .hardware import bin_per_stripe, stripe_bins

__all__ = ["Cancelled", "Context", "Rig", "bin_per_stripe", "stripe_bins"]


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
    """Numpy-friendly access to a pulse shaper instrument, the object or a station's."""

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
        path = st["calibration"].get("phase")
        self.cal = StripeCalibration.load(path) if path and Path(path).is_file() else None
        return st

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
