"""Per-stripe phase calibration of the SLM-S640d with the spectrometer (parallel polarizers).

    uv run scripts/calibrate_phase.py [--mode LO] [--exposure 1.5] [--avg 3]

For each mask M (A, then B):
  * the other mask is put in HIGH voltage mode at 4095 (retardance ~0.02-0.1 rad), the
    reference spectrum is taken with M also HIGH/4095 (T ~ 1);
  * M (in the working mode, LO by default) is swept over levels spaced ~evenly in phase;
  * T(level, lambda) = S / S_ref = cos^2(dphi / 2).
Per illuminated stripe (wavelength from calibration/pixelmap.json) the branch of the
arccos is fixed by fitting the factory 633 nm curve scaled by s(lambda) plus an offset;
the measured phases then refine that model. Unlit stripes get the scaled model, with
s(lambda) extrapolated linearly in 1/lambda.

Writes calibration/phase_<mode>.npz (+ dated copy and plots in data/phase_cal/<timestamp>/),
then verifies amplitude/phase targets using the new calibration.
"""

import argparse
import shutil
import time
from datetime import datetime
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from pulseshaping.slm import (CAL_DIR, N_PIXELS, JenoptikSLM, PhaseCalibration, PixelMap,
                              StripeCalibration, shape_to_levels)
from pulseshaping.spectrometer import ASEQSpectrometer

SETTLE_S = 0.3
REF_EVERY = 10
OTHER = {"A": "B", "B": "A"}


def sweep_levels(curve633: np.ndarray, step: float) -> np.ndarray:
    """Levels 0..4095 such that the factory retardance changes by ~``step`` rad between them."""
    targets = np.arange(curve633[-1], curve633[0], step)
    lv = np.interp(targets, curve633[::-1], np.arange(4096)[::-1])
    return np.unique(np.concatenate([[0, 4095], np.rint(lv)])).astype(int)


def measure_mask(slm, sp, mask, mode, levels, avg):
    other = OTHER[mask]
    full = lambda v: np.full(N_PIXELS, v)

    def spectrum():
        time.sleep(SETTLE_S)
        sp.get_raw_frame()
        return np.mean([sp.get_spectrum()[1] for _ in range(avg)], axis=0)

    def reference():
        slm.set_high_voltage(mask, True)
        slm.direct_pattern(mask, full(4095))
        s = spectrum()
        slm.set_high_voltage(mask, mode == "HI")
        return s, time.monotonic()

    slm.set_high_voltage(other, True)
    slm.direct_pattern(other, full(4095))
    refs, data, times = [reference()], [], []
    for i, lv in enumerate(levels):
        if i and i % REF_EVERY == 0:
            refs.append(reference())
        slm.direct_pattern(mask, full(lv))
        data.append(spectrum())
        times.append(time.monotonic())
        print(f"\r  mask {mask}: level {lv:4d} ({i + 1}/{len(levels)})", end="", flush=True)
    refs.append(reference())
    print()
    # reference interpolated in time (source drifts)
    rt = np.array([t for _, t in refs])
    rs = np.array([s for s, _ in refs])
    ref_at = []
    for t in times:
        k = int(np.clip(np.searchsorted(rt, t), 1, len(rt) - 1))
        w = float(np.clip((t - rt[k - 1]) / (rt[k] - rt[k - 1]), 0, 1))
        ref_at.append(rs[k - 1] * (1 - w) + rs[k] * w)
    return np.array(data), np.array(ref_at), rs.mean(0)


def fit_stripe(T, f, eps):
    """Retardance curve from transmission T(levels) using factory shape f (633 nm) as a guide.

    Model: dphi = s * (f - eps) + c ; T = cos^2(dphi/2). Returns (phi_abs, s, c, rms).
    """
    def cost(s, c):
        return np.mean((T[None] - np.cos(0.5 * (s[:, None] * (f - eps)[None] + c)) ** 2) ** 2, axis=-1)

    s_grid = np.linspace(0.4, 1.2, 801)
    s0 = s_grid[np.argmin(cost(s_grid, 0.0))]
    best = (np.inf, s0, 0.0)
    for c in np.linspace(-0.6, 0.6, 61):
        ss = np.linspace(s0 - 0.02, s0 + 0.02, 81)
        e = cost(ss, c)
        k = np.argmin(e)
        if e[k] < best[0]:
            best = (e[k], ss[k], c)
    err, s, c = best
    model = s * (f - eps) + c
    # exact phases on the branch closest to the model, where arccos is well conditioned
    a = np.arccos(np.sqrt(np.clip(T, 0, 1)))  # in [0, pi/2]
    half = model / 2
    k = np.round(half / np.pi)
    cands = np.stack([2 * (k * np.pi + a), 2 * (k * np.pi - a), 2 * ((k + 1) * np.pi - a), 2 * ((k - 1) * np.pi + a)])
    pick = np.argmin(np.abs(cands - model[None]), axis=0)
    meas = np.take_along_axis(cands, pick[None], axis=0)[0]
    good = (T > 0.08) & (T < 0.92)
    corr = np.zeros_like(model)
    if good.sum() > 5:
        idx = np.arange(len(T))
        corr = np.interp(idx, idx[good], (meas - model)[good])
        corr = np.convolve(np.pad(corr, 2, mode="edge"), np.ones(5) / 5, mode="valid")
    dphi = np.minimum.accumulate(model + corr)  # monotonically decreasing with level
    return dphi + s * eps, s, c, float(np.sqrt(err))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="LO", choices=["LO", "HI"])
    ap.add_argument("--exposure", type=float, default=1.5)
    ap.add_argument("--avg", type=int, default=3)
    ap.add_argument("--step", type=float, default=0.12, help="phase step at 633 nm between sweep levels (rad)")
    args = ap.parse_args()

    out = Path(__file__).resolve().parents[1] / "data" / "phase_cal" / datetime.now().strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    pm = PixelMap.load(CAL_DIR / "pixelmap.json")
    stripe_wl = pm.wavelength()
    fac = PhaseCalibration.from_factory(args.mode)
    fac_hi = PhaseCalibration.from_factory("HI")
    fcurve = {"A": fac.phi_a, "B": fac.phi_b}
    eps633 = {"A": fac_hi.phi_b[-1], "B": fac_hi.phi_a[-1]}  # residual of the *other* mask at HI/4095

    raw = {}
    with ASEQSpectrometer(exposure_ms=args.exposure) as sp, JenoptikSLM() as slm:
        wl = sp.wavelength
        t0 = (slm.temperature("A"), slm.temperature("B"))
        print(f"SLM temperature {t0[0]:.1f} / {t0[1]:.1f} C, mode {args.mode}")
        for mask in "AB":
            levels = sweep_levels(fcurve[mask], args.step)
            S, R, Rmean = measure_mask(slm, sp, mask, args.mode, levels, args.avg)
            raw[mask] = (levels, S, R, Rmean)
        t1 = (slm.temperature("A"), slm.temperature("B"))
        slm.init()
    np.savez(out / "raw.npz", wl=wl, **{f"{m}_{k}": v for m in "AB"
                                       for k, v in zip(("levels", "S", "R", "Rmean"), raw[m])})
    print(f"SLM temperature after: {t1[0]:.1f} / {t1[1]:.1f} C")

    # --- analysis per stripe ---
    half_w = 0.5 * np.abs(np.gradient(stripe_wl))
    phis, info = {}, {}
    for mask in "AB":
        levels, S, R, Rmean = raw[mask]
        T = S / np.where(R > 0, R, np.nan)
        f = np.interp(levels, np.arange(4096), fcurve[mask])
        lit = np.zeros(N_PIXELS, bool)
        phi = np.zeros((N_PIXELS, len(levels)))
        s_arr, c_arr, rms = np.full(N_PIXELS, np.nan), np.full(N_PIXELS, np.nan), np.full(N_PIXELS, np.nan)
        thresh = 0.15 * Rmean.max()
        for j in range(N_PIXELS):
            sel = np.abs(wl - stripe_wl[j]) <= max(half_w[j], 0.25)
            if not sel.any() or Rmean[sel].mean() < thresh:
                continue
            Tj = np.nanmean(T[:, sel], axis=1)
            phi[j], s_arr[j], c_arr[j], rms[j] = fit_stripe(Tj, f, eps633[mask])
            lit[j] = True
        # unlit stripes: scaled factory model, s linear in 1/lambda
        good = lit & (rms < 0.1)
        p = np.polyfit(1 / stripe_wl[good], s_arr[good], 1)
        c_med = np.median(c_arr[good])
        for j in np.where(~lit)[0]:
            s = np.polyval(p, 1 / stripe_wl[j])
            phi[j] = s * f + c_med
        phis[mask] = (levels, phi)
        info[mask] = dict(lit=lit, s=s_arr, c=c_arr, rms=rms, s_fit=p)
        print(f"Mask {mask}: {lit.sum()} stripes measured ({np.where(lit)[0].min()}-{np.where(lit)[0].max()}), "
              f"fit rms in T: median {np.nanmedian(rms):.3f}, max {np.nanmax(rms):.3f}; "
              f"s(800 nm) = {np.polyval(p, 1 / 800):.3f} (pure 1/lambda would be {633 / 800:.3f})")

    cal = StripeCalibration(phis["A"][0], phis["A"][1], phis["B"][0], phis["B"][1],
                            meta=dict(mode=args.mode, date=out.name, temperature=[*t0, *t1],
                                      measured_a=info["A"]["lit"], measured_b=info["B"]["lit"],
                                      pixelmap=list(pm.coeffs)))
    cal.save(out / f"phase_{args.mode}.npz")
    shutil.copy(out / f"phase_{args.mode}.npz", CAL_DIR / f"phase_{args.mode}.npz")

    # --- plots ---
    fig, ax = plt.subplots(2, 3, figsize=(15, 8))
    for r, mask in enumerate("AB"):
        levels, S, R, _ = raw[mask]
        T = S / np.where(R > 0, R, np.nan)
        lit = info[mask]["lit"]
        band = (wl > stripe_wl[lit].min()) & (wl < stripe_wl[lit].max())
        ax[r, 0].imshow(T[:, band], aspect="auto", vmin=0, vmax=1.1,
                        extent=[wl[band].min(), wl[band].max(), levels[-1], levels[0]])
        ax[r, 0].set(title=f"Mask {mask}: T(level, nm)", xlabel="nm", ylabel="level")
        j = np.where(lit)[0][len(np.where(lit)[0]) // 2]
        sel = np.abs(wl - stripe_wl[j]) <= max(half_w[j], 0.25)
        Tj = np.nanmean(T[:, sel], axis=1)
        dphi = phis[mask][1][j] - info[mask]["s"][j] * eps633[mask]
        ax[r, 1].plot(levels, Tj, ".", ms=3, label="measured")
        ax[r, 1].plot(levels, np.cos(dphi / 2) ** 2, lw=0.8, label="calibration")
        ax[r, 1].set(title=f"Mask {mask}, stripe {j} ({stripe_wl[j]:.0f} nm)", xlabel="level", ylabel="T")
        ax[r, 1].legend()
        for jj in np.where(lit)[0][:: max(1, lit.sum() // 6)]:
            ax[r, 2].plot(levels, phis[mask][1][jj], lw=0.8, label=f"{stripe_wl[jj]:.0f} nm")
        ax[r, 2].set(title=f"Mask {mask} retardance", xlabel="level", ylabel="rad")
        ax[r, 2].legend(fontsize=7)
    fig.tight_layout()
    fig.savefig(out / "phase_cal.png", dpi=85)

    # --- verification with the new calibration ---
    print("\nVerification (both masks in", args.mode, "mode):")
    lit = info["A"]["lit"] & info["B"]["lit"]
    j = np.arange(N_PIXELS)
    # Phases kept smooth (<~0.4 rad/stripe): faster stripe-to-stripe phase changes diffract
    # light out of the shaper and lower T regardless of calibration quality.
    chirp = 0.002 * (j - 260.0) ** 2
    tests = {
        "amp 1, phase 0": (np.ones(N_PIXELS), np.zeros(N_PIXELS)),
        "amp 1, chirp (<0.4 rad/stripe)": (np.ones(N_PIXELS), chirp),
        "amp 0.7": (np.full(N_PIXELS, 0.7), np.zeros(N_PIXELS)),
        "amp 0.4": (np.full(N_PIXELS, 0.4), np.zeros(N_PIXELS)),
        "amp 0.4, chirp": (np.full(N_PIXELS, 0.4), chirp),
        "amp cos (period 40 stripes)": (0.55 + 0.45 * np.cos(2 * np.pi * j / 40), np.zeros(N_PIXELS)),
    }
    results = {}
    with ASEQSpectrometer(exposure_ms=args.exposure) as sp, JenoptikSLM() as slm:
        def spectrum():
            time.sleep(SETTLE_S)
            sp.get_raw_frame()
            return np.mean([sp.get_spectrum()[1] for _ in range(args.avg)], axis=0)

        def ref():
            for m in "AB":
                slm.set_high_voltage(m, True)
            slm.set_levels(np.full(N_PIXELS, 4095), np.full(N_PIXELS, 4095))
            s = spectrum()
            for m in "AB":
                slm.set_high_voltage(m, args.mode == "HI")
            return s

        for name, (amp, ph) in tests.items():
            r0 = ref()
            la, lb = shape_to_levels(amp, ph, pm, cal)
            slm.set_levels(la, lb)
            T = spectrum() / np.where(r0 > 0, r0, np.nan)
            Ts = np.array([np.nanmean(T[np.abs(wl - stripe_wl[k]) <= max(half_w[k], 0.25)]) if lit[k] else np.nan
                           for k in range(N_PIXELS)])
            target = amp ** 2
            err = Ts[lit] - target[lit]
            results[name] = (Ts, target)
            print(f"  {name:28s}: target T {np.mean(target[lit]):.3f}, measured {np.nanmean(Ts[lit]):.3f}, "
                  f"rms error {np.sqrt(np.nanmean(err ** 2)):.3f}")
        slm.init()

    fig, ax = plt.subplots(len(tests), 1, figsize=(10, 2.2 * len(tests)), sharex=True)
    for a, (name, (Ts, target)) in zip(ax, results.items()):
        a.plot(np.where(lit)[0], target[lit], lw=1, label="target |E|^2")
        a.plot(np.where(lit)[0], Ts[lit], ".", ms=3, label="measured")
        a.set_title(name, fontsize=9)
        a.set_ylim(0, 1.2)
    ax[0].legend(fontsize=8)
    ax[-1].set_xlabel("stripe")
    fig.tight_layout()
    fig.savefig(out / "verification.png", dpi=85)
    print(f"\nCalibration saved: {CAL_DIR / f'phase_{args.mode}.npz'}\nPlots/data: {out}")


if __name__ == "__main__":
    main()
