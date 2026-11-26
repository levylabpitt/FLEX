"""End-to-end test of the shaper: SLM + spectrometer, parallel polarizers.

    uv run scripts/system_test.py [--exposure 1.5] [--avg 5]

1. Baseline with both masks at 4095 (nearly inactive).
2. Polarizer check: A = B = L for several L. Pure phase -> spectrum should not change.
3. Amplitude: A = 4095, sweep B. Transmission follows cos^2(dphi/2), with dphi
   depending on wavelength -> fringes that sweep across the spectrum.
4. Stripe map: darken blocks of stripes (B set for ~pi retardance) and locate the dips.

Saves data + plots to data/system_test/<timestamp>/.
"""

import argparse
import time
from datetime import datetime
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from pulseshaping.slm import N_PIXELS, JenoptikSLM, PhaseCalibration, PixelMap
from pulseshaping.spectrometer import ASEQSpectrometer

SETTLE_S = 0.3  # LC response time margin


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--exposure", type=float, default=1.5)
    ap.add_argument("--avg", type=int, default=5, help="frames averaged per point")
    ap.add_argument("--block", type=int, default=16, help="stripes per block in the map test")
    args = ap.parse_args()

    out = Path(__file__).resolve().parents[1] / "data" / "system_test" / datetime.now().strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)

    with ASEQSpectrometer(exposure_ms=args.exposure) as sp, JenoptikSLM() as slm:
        wl = sp.wavelength

        def measure():
            time.sleep(SETTLE_S)
            sp.get_raw_frame()  # discard a frame that may straddle the LC change
            return np.mean([sp.get_spectrum()[1] for _ in range(args.avg)], axis=0)

        def setab(a, b):
            slm.set_levels(np.broadcast_to(a, N_PIXELS), np.broadcast_to(b, N_PIXELS))

        print(f"SLM {slm.guid}, T = {slm.temperature('A'):.1f} C; spectrometer {wl[0]:.0f}-{wl[-1]:.0f} nm")

        # 1. baseline
        setab(4095, 4095)
        base = measure()
        band = base > 0.2 * base.max()
        noise = np.std([sp.get_spectrum()[1][band] / base[band] for _ in range(5)], axis=0).mean()
        print(f"Baseline: peak {base.max():.0f} counts at {wl[base.argmax()]:.1f} nm; "
              f"band {wl[band].min():.0f}-{wl[band].max():.0f} nm; single-frame noise {noise:.3f}")

        # 2. equal levels
        print("\nPolarizer check (A = B, expect ratio ~1):")
        equal = {}
        for lv in (0, 1000, 2000, 3000):
            setab(lv, lv)
            equal[lv] = measure() / np.where(base > 0, base, np.nan)
            r = equal[lv][band]
            print(f"  A=B={lv:4d}: mean ratio {np.nanmean(r):.3f}, min {np.nanmin(r):.3f}, max {np.nanmax(r):.3f}")

        # 3. amplitude sweep
        print("\nAmplitude sweep (A = 4095, B varied):")
        levels = np.array([4095, 3500, 3000, 2600, 2300, 2000, 1800, 1600, 1400, 1200, 1000, 800, 600, 400, 200, 0])
        sweep = []
        for lv in levels:
            setab(4095, lv)
            sweep.append(measure() / np.where(base > 0, base, np.nan))
            r = sweep[-1][band]
            print(f"  B={lv:4d}: mean T {np.nanmean(r):.3f}, min {np.nanmin(r):.3f}, max {np.nanmax(r):.3f}")
        sweep = np.array(sweep)

        # 4. stripe map: B level giving ~pi retardance at the band centre (factory curve, lambda-scaled)
        cal = PhaseCalibration.from_factory("LO")
        wl_c = float(np.average(wl[band], weights=base[band]))
        target_ref = np.pi * wl_c / cal.ref_wavelength_nm
        order = np.argsort(cal.phi_b)
        lv_pi = int(np.interp(target_ref, cal.phi_b[order], cal.levels[order]))
        print(f"\nStripe map: blocks of {args.block} stripes, B = {lv_pi} (~pi at {wl_c:.0f} nm)")
        all_starts, all_dips, all_depths = [], [], []
        for start in range(0, N_PIXELS - args.block + 1, 2 * args.block):
            setab(4095, 4095)
            ref = measure()  # fresh reference: the source spectrum drifts on a ~minute scale
            b = np.full(N_PIXELS, 4095)
            b[start:start + args.block] = lv_pi
            slm.set_levels(np.full(N_PIXELS, 4095), b)
            r = measure() / np.where(ref > 0, ref, np.nan)
            loss = np.where(band, 1 - r, 0)
            loss = np.convolve(np.nan_to_num(loss), np.ones(15) / 15, mode="same")
            k = loss.argmax()
            win = slice(max(k - 60, 0), k + 60)
            w = np.clip(loss[win], 0, None)
            all_starts.append(start)
            all_dips.append(float(np.sum(wl[win] * w) / max(np.sum(w), 1e-12)))
            all_depths.append(float(loss.max()))
        # keep dips clearly above the drift/noise floor
        thresh = max(0.3 * max(all_depths), 5 * noise)
        centres, dips, depths = [], [], []
        for start, d, depth in zip(all_starts, all_dips, all_depths):
            tag = f"dip at {d:6.1f} nm, depth {depth:.2f}" if depth >= thresh else f"no dip (depth {depth:.2f})"
            print(f"  stripes {start:3d}-{start + args.block - 1:3d}: {tag}")
            if depth >= thresh:
                centres.append(start + (args.block - 1) / 2)
                dips.append(d)
                depths.append(depth)

        slm.init()  # leave everything at 0 / LOW voltage

    # fit and plots
    pm = None
    if len(dips) >= 3:
        pm = PixelMap.fit(centres, dips, deg=2)
        resid = np.array(dips) - pm.wavelength(np.array(centres))
        print(f"\nStripe->wavelength fit: {pm.wavelength(np.array([0]))[0]:.1f} nm (stripe 0) to "
              f"{pm.wavelength(np.array([639]))[0]:.1f} nm (stripe 639); "
              f"{np.mean(np.gradient(pm.wavelength())):.3f} nm/stripe; rms residual {resid.std():.2f} nm")
        np.save(out / "pixelmap_coeffs.npy", np.array(pm.coeffs))

    np.savez(out / "data.npz", wl=wl, base=base, levels=levels, sweep=sweep, equal_levels=list(equal),
             equal=np.array(list(equal.values())), map_centres=centres, map_dips=dips, map_depths=depths)

    fig, ax = plt.subplots(2, 2, figsize=(13, 8))
    ax[0, 0].plot(wl, base, lw=0.7)
    ax[0, 0].set(title="Baseline (A=B=4095)", xlabel="nm", ylabel="counts")
    for lv, r in equal.items():
        ax[0, 1].plot(wl[band], r[band], lw=0.7, label=f"A=B={lv}")
    ax[0, 1].set(title="Equal levels / baseline (expect 1)", xlabel="nm", ylim=(0.5, 1.3))
    ax[0, 1].legend()
    im = ax[1, 0].imshow(sweep[:, band], aspect="auto", vmin=0, vmax=1.1, cmap="viridis",
                         extent=[wl[band].min(), wl[band].max(), len(levels) - 0.5, -0.5])
    ax[1, 0].set_yticks(range(len(levels)), levels)
    ax[1, 0].set(title="Transmission, A=4095, B swept", xlabel="nm", ylabel="B level")
    fig.colorbar(im, ax=ax[1, 0])
    if dips:
        ax[1, 1].plot(centres, dips, "o")
        if pm is not None:
            ax[1, 1].plot(np.arange(N_PIXELS), pm.wavelength(), lw=0.8)
    ax[1, 1].set(title="Stripe -> wavelength", xlabel="stripe", ylabel="nm")
    fig.tight_layout()
    fig.savefig(out / "system_test.png", dpi=90)
    print(f"\nSaved to {out}")


if __name__ == "__main__":
    main()
