"""Closed-loop spectral amplitude shaping with the SLM + spectrometer.

:func:`shape_spectrum` makes the output spectrum (binned per SLM stripe) proportional
to a target profile across the band the input light covers, keeping the phase flat:
T = k * target / input (k chosen so T <= 1 almost everywhere), refined by spectrometer
feedback. :func:`plot_result` draws input vs shaped spectra, the SLM mask/levels and the
flat-phase temporal intensity. Used by ``scripts/*_shape_demo.py``.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

import matplotlib.pyplot as plt
import numpy as np

from .slm import CAL_DIR, N_PIXELS, JenoptikSLM, PixelMap, StripeCalibration, shape_to_levels
from .spectrometer import ASEQSpectrometer

C_NM_FS = 299.792458  # speed of light, nm/fs
SETTLE_S = 0.3


@dataclass
class ShapeResult:
    wl: np.ndarray  # spectrometer axis (nm)
    s_in: np.ndarray  # unshaped spectrum
    s_out: np.ndarray  # shaped spectrum (last iteration)
    s_open: np.ndarray  # shaped spectrum without feedback
    stripe_wl: np.ndarray
    band: np.ndarray  # stripes used
    target: np.ndarray  # per stripe, 0..1
    k: float  # output = k * target (counts)
    o_open: np.ndarray  # per-stripe output, open loop
    o_out: np.ndarray  # per-stripe output, final
    amplitude: np.ndarray  # field amplitude sent to the SLM
    levels_a: np.ndarray
    levels_b: np.ndarray
    rms_errors: list  # per iteration, fraction of target peak

    def save(self, path) -> None:
        np.savez(path, **{k: v for k, v in self.__dict__.items()})


def shape_spectrum(
    target_fn: Callable[[np.ndarray], np.ndarray],
    *,
    exposure_ms: float = 1.5,
    avg: int = 5,
    iters: int = 3,
    threshold: float = 0.10,
    leave_on: bool = False,
) -> ShapeResult:
    """Shape the output spectrum to ``target_fn(stripe_wavelengths_nm)`` (values 0..1).

    ``target_fn`` receives the wavelengths of the stripes inside the band (input above
    ``threshold`` of its peak) and returns the desired relative spectral intensity there.
    """
    pm = PixelMap.load(CAL_DIR / "pixelmap.json")
    cal = StripeCalibration.load(CAL_DIR / "phase_LO.npz")
    swl = pm.wavelength()
    measured = cal.meta["measured_a"] & cal.meta["measured_b"]
    zero_phase = np.zeros(N_PIXELS)

    with ASEQSpectrometer(exposure_ms=exposure_ms) as sp, JenoptikSLM() as slm:
        wl = sp.wavelength
        half_w = np.maximum(0.5 * np.abs(np.gradient(swl)), 0.25)
        bins = [np.abs(wl - swl[j]) <= half_w[j] for j in range(N_PIXELS)]

        def spectrum():
            time.sleep(SETTLE_S)
            sp.get_raw_frame()
            return np.mean([sp.get_spectrum()[1] for _ in range(avg)], axis=0)

        def per_stripe(s):
            return np.array([s[b].mean() if b.any() else 0.0 for b in bins])

        def apply(amplitude):
            slm.set_levels(*shape_to_levels(np.clip(amplitude, 0, 1), zero_phase, pm, cal))
            return spectrum()

        s_in = apply(np.ones(N_PIXELS))
        i_in = per_stripe(s_in)
        band = measured & (i_in > threshold * i_in.max())
        tgt = np.zeros(N_PIXELS)
        tgt[band] = np.clip(target_fn(swl[band]), 0, 1)

        sel = band & (tgt > 0.2)
        k = float(np.percentile(i_in[sel] / tgt[sel], 5))
        amp = np.where(band, np.sqrt(np.clip(k * tgt / np.where(i_in > 0, i_in, np.inf), 0, 1)), 0.0)
        jb = np.where(band)[0]
        print(f"Band {swl[jb].min():.0f}-{swl[jb].max():.0f} nm (stripes {jb.min()}-{jb.max()}); "
              f"output scaled to {k / i_in.max():.2f} of the input peak")

        rms, outs = [], []
        for it in range(iters + 1):
            s_out = apply(amp)
            o = per_stripe(s_out)
            want = k * tgt
            err = (o - want)[band] / k
            rms.append(float(np.sqrt(np.mean(err ** 2))))
            outs.append((s_out, o))
            print(f"  iteration {it}: rms error {rms[-1]:.3f} of target peak")
            if it == iters:
                break
            i_in = per_stripe(apply(np.ones(N_PIXELS)))  # source drifts: refresh
            T_meas = np.clip(o / np.where(i_in > 0, i_in, np.inf), 1e-4, None)
            T_want = np.clip(want / np.where(i_in > 0, i_in, np.inf), 0, 1)
            gain = np.where(T_want > 0.01, np.sqrt(T_want / T_meas), 1.0)
            amp = np.where(band & (T_want > 0.01), np.clip(amp * gain ** 0.8, 0, 1), np.where(band, 0.0, amp))

        la, lb = shape_to_levels(np.clip(amp, 0, 1), zero_phase, pm, cal)
        if leave_on:
            print("Leaving the shape on the SLM (slm.init() clears it).")
        else:
            slm.init()

    return ShapeResult(wl, s_in, outs[-1][0], outs[0][0], swl, band, tgt, k, outs[0][1], outs[-1][1],
                       amp, la, lb, rms)


def temporal_intensity(wl_nm, spectrum, n=8192):
    """|E(t)|^2 for a flat spectral phase (transform limit); returns (t in fs, intensity)."""
    nu = C_NM_FS / wl_nm  # PHz
    order = np.argsort(nu)
    nu, s = nu[order], np.clip(spectrum[order], 0, None)
    grid = np.linspace(nu.min(), nu.max(), n)
    amp = np.sqrt(np.interp(grid, nu, s * wl_nm[order] ** 2))  # per-frequency density
    field = np.fft.fftshift(np.fft.fft(amp, 8 * n))
    t = np.fft.fftshift(np.fft.fftfreq(8 * n, grid[1] - grid[0]))
    return t, np.abs(field) ** 2


def plot_result(r: ShapeResult, title: str, t_range: float = 400.0):
    jb = np.where(r.band)[0]
    lo, hi = r.stripe_wl[jb].min(), r.stripe_wl[jb].max()
    b = r.band
    fig = plt.figure(figsize=(13, 9))
    gs = fig.add_gridspec(3, 2, height_ratios=[1.3, 1, 1])

    ax0 = fig.add_subplot(gs[0, :])
    ax0.plot(r.wl, r.s_in, lw=0.7, color="0.55", label="input (unshaped)")
    ax0.plot(r.wl, r.s_out, lw=0.9, color="C3", label=f"shaped output ({len(r.rms_errors) - 1} feedback iterations)")
    ax0.plot(r.stripe_wl[b], r.k * r.target[b], lw=1.6, color="k", ls="--", label="target")
    ax0.set(xlim=(lo - 15, hi + 15), xlabel="Wavelength (nm)", ylabel="Counts", title=title)
    ax0.legend()

    ax1 = fig.add_subplot(gs[1, 0])
    ax1.plot(r.stripe_wl[b], r.k * r.target[b], "k--", lw=1.4, label="target")
    ax1.plot(r.stripe_wl[b], r.o_open[b], ".", ms=3, color="C0", label=f"open loop (rms {r.rms_errors[0]:.3f})")
    ax1.plot(r.stripe_wl[b], r.o_out[b], ".", ms=3, color="C3", label=f"after feedback (rms {r.rms_errors[-1]:.3f})")
    ax1.set(xlabel="Wavelength (nm)", ylabel="Counts per stripe", title="Per-stripe output vs target")
    ax1.legend(fontsize=8)

    ax2 = fig.add_subplot(gs[1, 1])
    ax2.plot(r.stripe_wl[b], r.amplitude[b] ** 2, color="C2")
    ax2.set(xlabel="Wavelength (nm)", ylabel="SLM transmission |a|^2", ylim=(-0.05, 1.05),
            title="Applied SLM amplitude mask")

    ax3 = fig.add_subplot(gs[2, 0])
    ax3.plot(np.arange(N_PIXELS), r.levels_a, lw=0.8, label="mask A")
    ax3.plot(np.arange(N_PIXELS), r.levels_b, lw=0.8, label="mask B")
    ax3.axvspan(jb.min(), jb.max(), color="0.9", zorder=0)
    ax3.set(xlabel="Stripe", ylabel="Drive level", title="SLM drive levels (grey = band)")
    ax3.legend(fontsize=8)

    ax4 = fig.add_subplot(gs[2, 1])
    sel = (r.wl > lo - 20) & (r.wl < hi + 20)
    t, p_in = temporal_intensity(r.wl[sel], r.s_in[sel])
    _, p_out = temporal_intensity(r.wl[sel], r.s_out[sel])
    ax4.plot(t, p_in / p_in.max(), color="0.55", lw=0.9, label="input")
    ax4.plot(t, p_out / p_in.max(), color="C3", lw=0.9, label="shaped")
    ax4.set(xlim=(-t_range, t_range), xlabel="Time (fs)", ylabel="Intensity (norm. to input peak)",
            title="Temporal intensity IF the spectral phase were flat")
    ax4.legend(fontsize=8)
    fig.tight_layout()
    return fig
