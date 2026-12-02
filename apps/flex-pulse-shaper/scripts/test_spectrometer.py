"""Bring-up check for the ASEQ spectrometer.

    uv run scripts/test_spectrometer.py            # one spectrum, plotted
    uv run scripts/test_spectrometer.py --live     # live view (close window to stop)
    uv run scripts/test_spectrometer.py --exposure 50 --scans 4
"""

import argparse
import logging
import time

import matplotlib.pyplot as plt

from pulseshaping.spectrometer import ASEQSpectrometer, list_devices


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--exposure", type=float, default=10.0, help="exposure in ms")
    ap.add_argument("--scans", type=int, default=1, help="on-device averages")
    ap.add_argument("--live", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    print(f"Devices found: {list_devices()}")
    with ASEQSpectrometer(exposure_ms=args.exposure, num_scans=args.scans) as spec:
        print("Device parameters:", spec.get_acquisition_parameters())

        raw = spec.get_raw_frame()
        print(f"Raw frame: {raw.size} words, min {raw.min()}, max {raw.max()}")

        t0 = time.perf_counter()
        wl, counts = spec.get_spectrum()
        dt = time.perf_counter() - t0
        print(f"Spectrum: {wl[0]:.1f}-{wl[-1]:.1f} nm, peak {counts.max():.0f} counts "
              f"at {wl[counts.argmax()]:.1f} nm ({dt * 1e3:.0f} ms per acquisition)")
        if raw.max() >= 65000:
            print("WARNING: saturated -- reduce exposure")

        fig, ax = plt.subplots()
        (line,) = ax.plot(wl, counts, lw=0.8)
        ax.set_xlabel("Wavelength (nm)")
        ax.set_ylabel("Counts (dark subtracted)")
        ax.set_title(f"ASEQ, {spec.exposure_ms:g} ms x {spec.num_scans}")
        if not args.live:
            plt.show()
            return
        plt.ion()
        plt.show()
        while plt.fignum_exists(fig.number):
            _, counts = spec.get_spectrum()
            line.set_ydata(counts)
            ax.relim()
            ax.autoscale_view(scalex=False)
            plt.pause(0.01)


if __name__ == "__main__":
    main()
