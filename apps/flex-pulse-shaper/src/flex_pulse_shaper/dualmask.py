"""Dual-mask SLM math (Jenoptik SLM-S640d): target (amplitude, phase) <-> per-mask drive levels.

Geometry (datasheet): two nematic LC masks, extraordinary axes at +45 deg (mask A)
and -45 deg (mask B), 640 strips each, 97 um pitch, 12-bit drive (0..4095).

With a polarizer along x before the SLM and an analyzer along x after it, the
transmitted field of each strip is (common ordinary-ray phase dropped)::

    E_out / E_in = exp(i (phiA + phiB) / 2) * cos((phiA - phiB) / 2)

so the *sum* of the mask retardances sets the spectral phase and the *difference*
sets the amplitude. (Crossed analyzer: i exp(i(phiA+phiB)/2) sin((phiA-phiB)/2).)

This module is hardware-independent. Phase-vs-drive calibration is measured with
the spectrometer (see ``calibrate_*`` scripts, to come) and stored in
:class:`PhaseCalibration`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

N_PIXELS = 640
PIXEL_PITCH_MM = 0.097
MAX_LEVEL = 4095  # 12-bit


def masks_to_field(phi_a: np.ndarray, phi_b: np.ndarray, crossed: bool = False) -> np.ndarray:
    """Complex transmission per strip for given mask retardances (rad)."""
    s = np.exp(0.5j * (np.asarray(phi_a) + np.asarray(phi_b)))
    d = 0.5 * (np.asarray(phi_a) - np.asarray(phi_b))
    return 1j * s * np.sin(d) if crossed else s * np.cos(d)


def field_to_masks(amplitude: np.ndarray, phase: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Mask retardances (rad) giving ``amplitude`` (0..1) and ``phase`` (rad), parallel polarizers.

    phiA = phase + arccos(amplitude), phiB = phase - arccos(amplitude).
    Results are wrapped to [0, 2pi); the caller adds 2pi multiples if the
    calibrated range needs it (see :meth:`PhaseCalibration.levels_for`).
    """
    amplitude = np.clip(np.asarray(amplitude, dtype=float), 0.0, 1.0)
    delta = np.arccos(amplitude)
    phase = np.asarray(phase, dtype=float)
    return np.mod(phase + delta, 2 * np.pi), np.mod(phase - delta, 2 * np.pi)


@dataclass
class PixelMap:
    """Strip index -> wavelength (nm), from a linear-dispersion fit ``wl = c0 + c1*px + c2*px^2``."""

    coeffs: tuple[float, ...] = (0.0, 1.0)  # placeholder until measured

    def wavelength(self, pixel: np.ndarray | None = None) -> np.ndarray:
        px = np.arange(N_PIXELS) if pixel is None else np.asarray(pixel, dtype=float)
        return np.polynomial.polynomial.polyval(px, self.coeffs)

    @classmethod
    def fit(cls, pixels, wavelengths, deg: int = 2) -> PixelMap:
        return cls(tuple(float(c) for c in np.polynomial.polynomial.polyfit(pixels, wavelengths, deg)))

    def save(self, path: str | Path, **meta) -> None:
        Path(path).write_text(json.dumps({"coeffs": list(self.coeffs), **meta}, indent=2))

    @classmethod
    def load(cls, path: str | Path) -> PixelMap:
        return cls(tuple(json.loads(Path(path).read_text())["coeffs"]))


@dataclass
class StripeCalibration:
    """Measured retardance vs drive level for every stripe of both masks.

    ``phi_a[j]`` is the retardance (rad) of mask A, stripe ``j``, at drive levels
    ``levels_a`` (same for B). Curves decrease with level. Stripes that were not
    illuminated during calibration are filled from a scaled factory model
    (``meta["measured"]`` marks which were measured). Made by ``scripts/calibrate_phase.py``.
    """

    levels_a: np.ndarray  # (Ma,) increasing
    phi_a: np.ndarray  # (640, Ma)
    levels_b: np.ndarray  # (Mb,)
    phi_b: np.ndarray  # (640, Mb)
    meta: dict = field(default_factory=dict)

    @staticmethod
    def _level(target: np.ndarray, levels: np.ndarray, curves: np.ndarray) -> np.ndarray:
        two_pi = 2 * np.pi
        out = np.empty(N_PIXELS)
        for j in range(N_PIXELS):
            c = curves[j]
            lo, hi = c.min(), c.max()
            if hi - lo < two_pi:
                raise ValueError(f"stripe {j}: calibrated range {hi - lo:.2f} rad < 2pi")
            # smallest retardance >= lo  ->  highest usable level (faster, more stable LC)
            t = target[j] + two_pi * np.ceil((lo - target[j]) / two_pi)
            out[j] = np.interp(t, c[::-1], levels[::-1])
        return np.clip(np.rint(out), 0, MAX_LEVEL).astype(np.uint16)

    def levels_for(self, phi_a: np.ndarray, phi_b: np.ndarray, wavelengths_nm=None):
        """Drive levels (uint16) for target retardances per stripe (wavelengths unused)."""
        return (self._level(np.asarray(phi_a, float), self.levels_a, self.phi_a),
                self._level(np.asarray(phi_b, float), self.levels_b, self.phi_b))

    def phase_of(self, levels_a: np.ndarray, levels_b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Inverse: retardances (rad) produced by given per-stripe levels."""
        pa = np.array([np.interp(levels_a[j], self.levels_a, self.phi_a[j]) for j in range(N_PIXELS)])
        pb = np.array([np.interp(levels_b[j], self.levels_b, self.phi_b[j]) for j in range(N_PIXELS)])
        return pa, pb

    def save(self, path: str | Path) -> None:
        np.savez(path, levels_a=self.levels_a, phi_a=self.phi_a, levels_b=self.levels_b,
                 phi_b=self.phi_b, meta=np.array(self.meta, dtype=object))

    @classmethod
    def load(cls, path: str | Path) -> StripeCalibration:
        d = np.load(path, allow_pickle=True)
        return cls(d["levels_a"], d["phi_a"], d["levels_b"], d["phi_b"], d["meta"].item())


@dataclass
class PhaseCalibration:
    """Retardance vs drive level, per mask, measured at ``ref_wavelength_nm``.

    Retardance at other wavelengths is scaled as ``phi(lambda) = phi_ref * lambda_ref / lambda``
    (ignores LC birefringence dispersion -- good to ~10 % over a few tens of nm;
    a per-wavelength table can replace this later).
    """

    ref_wavelength_nm: float
    levels: np.ndarray  # shape (M,), increasing drive levels
    phi_a: np.ndarray  # shape (M,), unwrapped retardance of mask A at those levels (rad)
    phi_b: np.ndarray  # shape (M,), same for mask B
    meta: dict = field(default_factory=dict)

    def _level(self, phi_target: np.ndarray, phi_curve: np.ndarray, wl: np.ndarray) -> np.ndarray:
        # Retardance curve rescaled to each strip's wavelength.
        scale = self.ref_wavelength_nm / wl  # (640,)
        lo = phi_curve.min() * scale
        hi = phi_curve.max() * scale
        two_pi = 2 * np.pi
        # Lift target into the available window [lo, hi) by adding 2pi multiples.
        t = phi_target + two_pi * np.ceil((lo - phi_target) / two_pi)
        if np.any(t > hi + 1e-9):
            raise ValueError("Calibrated retardance range < 2pi at some wavelengths")
        # phi_curve is monotonic in level (LC retardance decreases with voltage; handle either sign).
        order = np.argsort(phi_curve)
        out = np.empty_like(t)
        for i, (ti, si) in enumerate(zip(t, scale, strict=True)):
            out[i] = np.interp(ti / si, phi_curve[order], self.levels[order])
        return np.clip(np.rint(out), 0, MAX_LEVEL).astype(np.uint16)

    def levels_for(self, phi_a: np.ndarray, phi_b: np.ndarray, wavelengths_nm: np.ndarray):
        """Drive levels (uint16, 0..4095) for target retardances on each strip."""
        wl = np.asarray(wavelengths_nm, dtype=float)
        return self._level(phi_a, self.phi_a, wl), self._level(phi_b, self.phi_b, wl)

    def save(self, path: str | Path) -> None:
        np.savez(path, ref_wavelength_nm=self.ref_wavelength_nm, levels=self.levels,
                 phi_a=self.phi_a, phi_b=self.phi_b, meta=np.array(self.meta, dtype=object))

    @classmethod
    def from_factory(cls, voltage: str = "HI", guid: str = "19980008664C20B1") -> PhaseCalibration:
        """Jenoptik's factory curves (633 nm) shipped on the CD, for ``voltage`` 'HI' or 'LO' mode.

        File format: line 1 = wavelength (nm), then 4096 retardances (rad) for counts 0..4095.
        """
        folder = Path(__file__).with_name("factory_cal")
        curves = {}
        for mask in "AB":
            vals = np.loadtxt(folder / f"voltdep_{guid}_{mask}_{voltage.upper()}_.dat")
            wl, curves[mask] = float(vals[0]), vals[1:]
        return cls(wl, np.arange(len(curves["A"]), dtype=float), curves["A"], curves["B"],
                   {"source": "factory", "voltage": voltage.upper(), "guid": guid})

    @classmethod
    def load(cls, path: str | Path) -> PhaseCalibration:
        d = np.load(path, allow_pickle=True)
        return cls(float(d["ref_wavelength_nm"]), d["levels"], d["phi_a"], d["phi_b"], d["meta"].item())


def shape_to_levels(
    amplitude: np.ndarray, phase: np.ndarray, pixel_map: PixelMap, cal: PhaseCalibration | StripeCalibration
) -> tuple[np.ndarray, np.ndarray]:
    """Target (amplitude, phase) per strip -> (levels_A, levels_B), each 640 x uint16."""
    phi_a, phi_b = field_to_masks(amplitude, phase)
    return cal.levels_for(phi_a, phi_b, pixel_map.wavelength())
