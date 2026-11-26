# pulseshaping

4f pulse shaper control:

    input -> polarizer -> grating -> OAPM -> SLM (Jenoptik SLM-S640d) -> OAPM -> grating -> polarizer -> ASEQ spectrometer

## Layout

- `src/pulseshaping/spectrometer/` – ASEQ CCD spectrometer driver (ctypes over the vendor `libspectr` DLL, USB HID).
- `src/pulseshaping/slm/` – Jenoptik SLM-S640d:
  - `jenoptik.py` – `JenoptikSLM` driver. Jenoptik's `slms.dll` is 32-bit only, so it runs in a
    32-bit Python helper (`_slms_server.py`) that the driver starts automatically.
  - `dualmask.py` – (amplitude, phase) <-> mask A/B drive levels; pixel->wavelength map;
    phase calibration (`PhaseCalibration.from_factory()` loads the 633 nm factory curves).
- `scripts/` – bring-up and experiment scripts.
- `Jenoptik__SLM/` – vendor CD contents (manual in `docs/`).

## Setup

```
uv sync
uv python install cpython-3.12-windows-x86    # 32-bit Python for the SLM DLL
uv run scripts/test_spectrometer.py
uv run scripts/test_spectrometer.py --live --exposure 20
uv run python -m pulseshaping.slm.jenoptik     # SLM: connect, print version/temperature
```

## Calibration (light through the shaper, parallel polarizers, SLM warmed up 30 min)

```
uv run scripts/system_test.py --block 8      # checks + stripe->wavelength map
uv run scripts/calibrate_phase.py            # per-stripe phase curves, both masks (~6 min)
```

Results live in `calibration/` (`pixelmap.json`, `phase_LO.npz`); raw data and plots in `data/`.
Using them:

```python
from pulseshaping.slm import CAL_DIR, JenoptikSLM, PixelMap, StripeCalibration, shape_to_levels
pm = PixelMap.load(CAL_DIR / "pixelmap.json")
cal = StripeCalibration.load(CAL_DIR / "phase_LO.npz")
with JenoptikSLM() as slm:                              # init -> LO voltage mode
    slm.set_levels(*shape_to_levels(amplitude, phase, pm, cal))   # 640-element arrays
```

## Amplitude-shaping demos (closed loop with the spectrometer, flat phase)

```
uv run scripts/amplitude_shape_demo.py                     # ramp | zero | Gaussian | zero | step + ramp
uv run scripts/sine_shape_demo.py --periods 5 --depth 1    # sinusoidal spectrum
```

Both leave the shape on the SLM and open a plot; `--no-show` saves the plot and resets the SLM.
Shared code: `src/pulseshaping/amplitude.py` (`shape_spectrum(target_fn)`, `plot_result`).

Keep spectral phases smooth: stripe-to-stripe phase steps above ~0.5 rad diffract light out of
the shaper (T drops to ~0.85 at ~1.5 rad/stripe).

SLM USB driver: the SLM uses libusb-win32. Run `Jenoptik__SLM/Setup.exe` as administrator once
(Ruby is optional), or install the libusb-win32 driver for the device with Zadig. Device Manager
should then show "Jenoptik SLM-S". Let the SLM warm up 30 min before calibrating (retardance
drifts ~0.6 %/°C).
