"""Spectrum analysis helpers (pure numpy)."""

from __future__ import annotations

import numpy as np

C_NM_FS = 299.792458  # speed of light, nm/fs


def smooth(s: np.ndarray, n: int = 15) -> np.ndarray:
    return np.convolve(s, np.ones(n) / n, mode="same")


def width_at(wl: np.ndarray, s: np.ndarray, fraction: float) -> tuple[float, float]:
    """Outermost wavelengths where the (smoothed) spectrum exceeds ``fraction`` of its peak."""
    sm = smooth(s)
    idx = np.where(sm >= fraction * sm.max())[0]
    if idx.size == 0:
        return float("nan"), float("nan")
    return float(wl[idx.min()]), float(wl[idx.max()])


def temporal_intensity(wl_nm, spectrum, phase=None, n=4096, pad=8):
    """|E(t)|^2 from a spectrum (+ optional spectral phase on the same grid); t in fs."""
    nu = C_NM_FS / np.asarray(wl_nm, float)  # PHz
    order = np.argsort(nu)
    nu = nu[order]
    s = np.clip(np.asarray(spectrum, float)[order], 0, None) * np.asarray(wl_nm, float)[order] ** 2
    grid = np.linspace(nu.min(), nu.max(), n)
    field = np.sqrt(np.interp(grid, nu, s)).astype(complex)
    if phase is not None:
        field *= np.exp(1j * np.interp(grid, nu, np.asarray(phase, float)[order]))
    e = np.fft.fftshift(np.fft.fft(field, pad * n))
    t = np.fft.fftshift(np.fft.fftfreq(pad * n, grid[1] - grid[0]))
    return t, np.abs(e) ** 2


def fwhm(x: np.ndarray, y: np.ndarray) -> float:
    idx = np.where(y >= 0.5 * y.max())[0]
    return float(x[idx.max()] - x[idx.min()]) if idx.size else float("nan")


def spectrum_stats(wl: np.ndarray, s: np.ndarray, region: tuple[float, float] | None = None) -> dict:
    sel = np.ones_like(wl, bool) if region is None else (wl >= region[0]) & (wl <= region[1])
    w, v = wl[sel], s[sel]
    sm = smooth(v)
    pos = np.clip(v, 0, None)
    out = {
        "peak": float(v.max()),
        "peak_wl": float(w[sm.argmax()]),
        "centroid": float(np.sum(w * pos) / max(pos.sum(), 1e-12)),
    }
    for key, f in (("fwhm", 0.5), ("e2", np.exp(-2)), ("fwtm", 0.1)):
        a, b = width_at(w, v, f)
        out[key] = (a, b, b - a)
    lo, hi = width_at(w, v, 0.01)
    if np.isfinite(lo) and hi > lo:
        keep = (w >= lo) & (w <= hi)
        t, it = temporal_intensity(w[keep], np.clip(sm[keep], 0, None))
        out["tl_fs"] = fwhm(t, it)
    else:
        out["tl_fs"] = float("nan")
    return out
