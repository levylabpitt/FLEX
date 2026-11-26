"""Applying shapes: open loop and closed loop (spectrometer feedback on the amplitude)."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..rig import Context, Rig
from ..shapes import Design


@dataclass
class ShapeRun:
    amplitude: np.ndarray  # final per-stripe field amplitude sent
    phase: np.ndarray
    levels_a: np.ndarray
    levels_b: np.ndarray
    spectrum: np.ndarray  # final measured spectrum (spectrometer pixels)
    per_stripe: np.ndarray  # final measured output per stripe
    input_per_stripe: np.ndarray  # unshaped (amplitude 1, same phase) per stripe, last measured
    rms: list  # per iteration, relative to the target peak (nan if no target)
    open_loop_spectrum: np.ndarray


EDGE_STRIPES = 2  # band-edge stripes excluded from the error: spectrometer blur mixes in the neighbours


def _rms(out, target, band):
    sel = band & np.isfinite(target)
    idx = np.where(sel)[0]
    if idx.size > 2 * EDGE_STRIPES + 2:
        sel[idx[:EDGE_STRIPES]] = False
        sel[idx[-EDGE_STRIPES:]] = False
    if not sel.any():
        return float("nan")
    peak = np.nanmax(target[sel])
    return float(np.sqrt(np.mean(((out - target)[sel] / max(peak, 1e-12)) ** 2)))


def run_shape(rig: Rig, ctx: Context, d: Design, iterations: int = 0, avg: int = 3) -> ShapeRun:
    """Apply a design; with ``iterations`` > 0, refine the amplitude from spectrometer feedback.

    Feedback target: in output mode the absolute per-stripe output ``d.target_out``; in mask
    mode the transmission ``d.T`` relative to a freshly measured unshaped input.
    """
    ones = np.ones_like(d.amplitude)
    n_steps = 2 * iterations + 2
    ctx.progress(0, "measuring unshaped input")
    rig.apply_shape(ones, d.phase)
    s_in = rig.spectrum(avg, settle=True)
    i_in = rig.per_stripe(s_in)
    amp = d.amplitude.copy()
    rms, open_loop = [], None
    mask_mode = d.k is None
    for it in range(iterations + 1):
        ctx.progress((2 * it + 1) / n_steps, f"iteration {it}/{iterations}" if iterations else "applying")
        la, lb = rig.apply_shape(amp, d.phase)
        s = rig.spectrum(avg, settle=True)
        o = rig.per_stripe(s)
        want = i_in * d.T if mask_mode else d.target_out
        rms.append(_rms(o, np.where(d.band, want, np.nan), d.band))
        if open_loop is None:
            open_loop = s
        ctx.data("shape_iteration", {"iteration": it, "spectrum": s, "per_stripe": o, "rms": rms[-1],
                                     "target": want})
        if it == iterations:
            break
        ctx.progress((2 * it + 2) / n_steps, f"iteration {it}: refreshing input")
        rig.apply_shape(ones, d.phase)
        i_in = rig.per_stripe(rig.spectrum(avg, settle=True))
        valid = i_in > 0.02 * max(i_in.max(), 1e-12)
        T_meas = np.clip(o / np.where(valid, i_in, np.inf), 1e-4, None)
        T_want = d.T if mask_mode else np.clip(np.nan_to_num(d.target_out) / np.where(valid, i_in, np.inf), 0, 1)
        adjust = d.band & valid & (T_want > 0.01)
        gain = np.where(adjust, np.sqrt(T_want / T_meas), 1.0)
        amp = np.where(adjust, np.clip(amp * gain ** 0.8, 0, 1), amp)
    ctx.progress(1, "done")
    return ShapeRun(amp, d.phase, la, lb, s, o, i_in, rms, open_loop)
