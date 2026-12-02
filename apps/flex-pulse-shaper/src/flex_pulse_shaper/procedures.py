"""Procedures for run scripts and AI agents: several shaper operations with a check of the result.

They take the shaper instrument, either the station's (``station.shaper`` in a
run) or a local :class:`~flex_pulse_shaper.instrument.PulseShaper`, and use
only its operations.
"""

from __future__ import annotations

from typing import Any

import numpy as np


def apply_and_verify(shaper: Any, wavelengths_nm: list[float], transmission: list[float],
                     outside: float = 1.0, avg: int = 5, step_nm: float = 5.0,
                     **phase: float) -> dict[str, Any]:
    """Apply a transmission profile and measure what it did.

    1. Full transmission with the same phase, then a spectrum: the reference.
    2. The requested profile, then a spectrum.
    3. Their ratio is the transmission achieved. It is compared with the request
       where there is light, in ``step_nm`` bins.

    Returns the operation's result, the comparison and the rms error. ``phase``:
    gdd, tod, fod, lam0 as for ``apply_transmission``.
    """
    span = [min(wavelengths_nm), max(wavelengths_nm)]
    shaper.apply_transmission(span, [1.0, 1.0], outside=1.0, **phase)
    wl = np.asarray(shaper.wavelength(), dtype=float)
    reference = np.asarray(shaper.spectrum(avg, True), dtype=float)
    applied = shaper.apply_transmission(wavelengths_nm, transmission, outside=outside, **phase)
    shaped = np.asarray(shaper.spectrum(avg, True), dtype=float)

    order = np.argsort(wavelengths_nm)
    wanted = np.interp(wl, np.asarray(wavelengths_nm, float)[order], np.asarray(transmission, float)[order],
                       left=outside, right=outside)
    lit = reference > 0.05 * max(float(reference.max()), 1e-12)
    rows = []
    if lit.any():
        edges = np.arange(wl[lit].min(), wl[lit].max() + step_nm, step_nm)
        for lo, hi in zip(edges[:-1], edges[1:], strict=True):
            sel = lit & (wl >= lo) & (wl < hi)
            if sel.sum() >= 3:
                rows.append({"nm": round(float((lo + hi) / 2), 1),
                             "requested": round(float(wanted[sel].mean()), 3),
                             "measured": round(float(shaped[sel].sum() / max(reference[sel].sum(), 1e-12)), 3)})
    errors = [r["measured"] - r["requested"] for r in rows]
    return {
        "applied": applied,
        "comparison": rows,
        "rms_error": round(float(np.sqrt(np.mean(np.square(errors)))), 3) if errors else None,
        "note": "measured = shaped / unshaped spectrum, where there is light; the spectrometer's "
                "resolution blurs sharp edges over a few nm",
    }
