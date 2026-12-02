# pulseshaping

4f pulse shaper control:

    input -> polarizer -> grating -> OAPM -> SLM (Jenoptik SLM-S640d) -> OAPM -> grating -> polarizer -> ASEQ spectrometer

Polarizers parallel (both horizontal); the SLM's two masks sit at ±45°.

## GUI

```
uv run pulseshaping-gui          # real instruments
uv run pulseshaping-gui --sim    # simulated spectrometer + SLM (no hardware needed)
```

- **Status strip** (tab-bar corner): spectrometer, SLM (temperature, voltage modes, 30 min warm-up) and active
  calibration (amber when the SLM temperature moved > 1 °C since calibrating); click it for the
  **Status & Log** tab (details, connect/disconnect, full log). Running jobs show in the bottom bar with Cancel.
- Dark theme throughout (`gui/theme.py`); plot/control splitters are draggable.
- **Spectrum**: live view, exposure/auto-exposure, background and reference capture, transmission view,
  nm/THz axis with SLM stripe numbers on top, FWHM/1/e²/FWTM/transform-limit readout, frozen traces, save.
- **SLM**: drive levels and predicted |E|²/phase, whole mask, single stripe, moving block for alignment,
  voltage modes, init.
- **Calibration**: 1 checks (equal-level and extinction) · 2 stripe map · 3 per-stripe phase calibration
  (threshold sets the wavelength coverage) · 4 verify · library of calibrations (activate / make default).
- **Shaping**: band, amplitude presets (Gaussian, super-Gaussian, sine, notch, ramp, demo shape, formula)
  as a transmission mask or as an output-spectrum target, phase (GDD/TOD/FOD, sine phase, formula) with a
  stripe-slope check, preview (spectrum, phase, time, SLM levels), Apply or closed-loop Optimize, save/load shapes.

Everything is logged to the panel and to `data/<date>/session_*.log`; measurements and applied shapes are
saved to `data/<date>/`. Simulator calibrations go to `data/sim_calibration/`, never to `calibration/`.

## Layout

- `src/pulseshaping/spectrometer/` – ASEQ CCD spectrometer driver (ctypes over the vendor `libspectr` DLL, USB HID).
- `src/pulseshaping/slm/` – Jenoptik SLM-S640d: `jenoptik.py` driver (vendor `slms.dll` is 32-bit only, so it
  runs in a 32-bit Python helper, `_slms_server.py`, started automatically); `dualmask.py` (amplitude/phase <->
  mask levels, stripe map, calibrations).
- `src/pulseshaping/rig.py` – instrument-agnostic access (real or simulated) used by routines and the GUI.
- `src/pulseshaping/routines/` – calibration and shaping routines shared by the GUI and the scripts.
- `src/pulseshaping/shapes.py` – amplitude presets and phase specification (pure numpy).
- `src/pulseshaping/sim.py` – simulated instruments.
- `src/pulseshaping/gui/` – the GUI (PySide6 + pyqtgraph).
- `scripts/` – command-line versions of the same steps.
- `calibration/` – active calibrations (`pixelmap.json`, `phase_LO.npz`) and `history/`.
- `Jenoptik__SLM/` – vendor CD contents (not in git; manual in `docs/`).

## Setup

```
uv sync
uv python install cpython-3.12-windows-x86    # 32-bit Python for the SLM DLL
```

SLM USB driver: the SLM uses libusb-win32. Run `Jenoptik__SLM/Setup.exe` as administrator once
(Ruby is optional), or install the libusb-win32 driver for the device with Zadig. Device Manager
should then show "Jenoptik SLM-S".

## Scripts (all accept `--sim`)

```
uv run scripts/test_spectrometer.py --live              # spectrometer only
uv run scripts/system_test.py [--accept]                # checks + stripe map (--accept: new default map)
uv run scripts/calibrate_phase.py [--threshold 5]       # per-stripe phase calibration + verification
uv run scripts/amplitude_shape_demo.py                  # ramp | zero | Gaussian | zero | step + ramp
uv run scripts/sine_shape_demo.py --periods 5           # sinusoidal spectrum
uv run scripts/gui_smoke.py                             # headless GUI test in simulation (screenshots)
```

Calibrate with light through the shaper and the SLM warmed up 30 min (retardance drifts ~0.6 %/°C).

Using a calibration from Python:

```python
from pulseshaping.rig import open_rig
with open_rig() as rig:                                   # connects, loads calibration/, inits the SLM
    rig.apply_shape(amplitude, phase)                     # 640-element arrays (0..1, rad)
```

Keep spectral phases smooth: stripe-to-stripe phase steps above ~0.5 rad diffract light out of
the shaper (T drops to ~0.85 at ~1.5 rad/stripe).
