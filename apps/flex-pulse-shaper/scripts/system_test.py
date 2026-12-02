"""End-to-end check of the shaper + stripe->wavelength map (parallel polarizers).

    uv run scripts/system_test.py [--block 8] [--avg 3] [--accept] [--sim]

1. Polarizer check: A = B (pure phase) should leave T ~ 1; extinction from a B sweep.
2. Stripe map: dark blocks of stripes on mask B, locate the dips, fit stripe -> wavelength.

--accept saves the new map to calibration/history/ and makes it the default
(calibration/pixelmap.json). Data + plots go to data/system_test/<timestamp>/.
Same routines as the GUI's Calibration tab (flex_pulse_shaper/routines/calibration.py).
"""

import argparse
import shutil
from datetime import datetime

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from flex_pulse_shaper import paths
from flex_pulse_shaper.dualmask import N_PIXELS
from flex_pulse_shaper.rig import Context, open_rig
from flex_pulse_shaper.routines.calibration import polarizer_check, stripe_map


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--exposure", type=float, default=1.5)
    ap.add_argument("--avg", type=int, default=3)
    ap.add_argument("--block", type=int, default=8, help="stripes per block in the map test")
    ap.add_argument("--accept", action="store_true", help="save the map as the new default")
    ap.add_argument("--sim", action="store_true", help="simulated instruments")
    args = ap.parse_args()

    out = paths.data_dir() / "system_test" / datetime.now().strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    ctx = Context()

    with open_rig(sim=args.sim, exposure_ms=args.exposure) as rig:
        st = rig.state()
        print(f"SLM {st['guid']}, T = {st['temperatures'][0]:.1f} C; "
              f"spectrometer {rig.wavelength[0]:.0f}-{rig.wavelength[-1]:.0f} nm")
        chk = polarizer_check(rig, ctx, args.avg)
        print("\nPolarizer check (A = B, expect ~1): " +
              ", ".join(f"{lv}: {t:.3f}" for lv, t in chk["equal"].items()) + ("  OK" if chk["equal_ok"] else "  CHECK"))
        print(f"Extinction: T_min {chk['T_min']:.3f} at B={chk['level_min']} -> {chk['extinction_ratio']:.0f}:1"
              + ("  OK" if chk["extinction_ok"] else "  CHECK"))
        m = stripe_map(rig, ctx, args.block, args.avg)

    pm = m["pixelmap"]
    print(f"\nStripe map: {len(m['dips'])} dips, {m['nm_per_stripe']:.3f} nm/stripe, rms residual {m['rms_nm']:.2f} nm; "
          f"stripe 0 -> {pm.wavelength(np.array([0]))[0]:.1f} nm, 639 -> {pm.wavelength(np.array([639]))[0]:.1f} nm")
    np.savez(out / "data.npz", extinction_levels=chk["extinction_levels"], extinction_T=chk["extinction_T"],
             map_centres=m["centres"], map_dips=m["dips"], map_depths=m["depths"], pixelmap=np.array(pm.coeffs))
    pm.save(out / "pixelmap.json", rms_nm=m["rms_nm"], sim=args.sim)
    if args.accept:
        if args.sim:
            print("--accept ignored in simulation")
        else:
            hist = paths.history_dir()
            hist.mkdir(parents=True, exist_ok=True)
            stamp = out.name
            pm.save(hist / f"pixelmap_{stamp}.json", date=stamp, rms_nm=m["rms_nm"],
                    stripes_measured=[float(m["centres"].min()), float(m["centres"].max())])
            shutil.copy(hist / f"pixelmap_{stamp}.json", paths.calibration_dir() / "pixelmap.json")
            print(f"New default map: calibration/pixelmap.json (copy in history/pixelmap_{stamp}.json)")

    fig, ax = plt.subplots(1, 2, figsize=(13, 4.5))
    ax[0].plot(chk["extinction_levels"], chk["extinction_T"], "o-")
    ax[0].set(xlabel="B level (A = 4095)", ylabel="mean T", title=f"Extinction {chk['extinction_ratio']:.0f}:1")
    ax[1].plot(m["centres"], m["dips"], "o")
    ax[1].plot(np.arange(N_PIXELS), pm.wavelength(), lw=0.8)
    ax[1].set(xlabel="stripe", ylabel="nm", title=f"Stripe map ({m['nm_per_stripe']:.3f} nm/stripe)")
    fig.tight_layout()
    fig.savefig(out / "system_test.png", dpi=90)
    print(f"\nSaved to {out}")


if __name__ == "__main__":
    main()
