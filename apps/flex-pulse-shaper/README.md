# flex-pulse-shaper

Control of the lab's 4f pulse shaper:

    input -> polarizer -> grating -> OAPM -> SLM (Jenoptik SLM-S640d) -> OAPM -> grating -> polarizer -> ASEQ spectrometer

Polarizers parallel (both horizontal); the SLM's two masks sit at ±45°.

The app opens the SLM and the spectrometer and serves the shaper to FLEX on port
29524, so runs, the dashboard and AI agents use the same shaper the window shows.

## Install

From the FLEX checkout (`%LOCALAPPDATA%\flex\src` on a lab PC):

```powershell
pip install -e apps/flex-pulse-shaper
```

```powershell
flex shortcuts --app pulse-shaper
```

The SLM's vendor library is 32-bit only, so the SLM driver runs it in a 32-bit
helper process. That needs a 32-bit Python, once:

```powershell
uv python install cpython-3.12-windows-x86
```

The SLM uses libusb-win32: run the vendor CD's `Setup.exe` as administrator
once, or install the libusb-win32 driver for the device with Zadig. Device
Manager should then show "Jenoptik SLM-S".

## Run

```
flex-pulse-shaper                  # the window
flex-pulse-shaper --sim            # simulated instruments
flex-pulse-shaper --headless       # no window: serves until Ctrl+C
```

While a FLEX run holds the shaper, the live spectrum continues and changes from
the window are refused with the name of the run.

- **Status strip** (tab-bar corner): spectrometer, SLM (temperature, voltage
  modes, 30 min warm-up) and active calibration (amber when the SLM
  temperature moved more than 1 °C since calibrating). Click it for the
  **Status & Log** tab. Running jobs show in the bottom bar with Cancel.
- **Spectrum**: live view, exposure and auto-exposure, background and
  reference capture, transmission view, nm/THz axis with SLM stripe numbers,
  FWHM / 1/e² / FWTM / transform-limit readout, frozen traces, save.
- **SLM**: drive levels and predicted |E|² and phase, whole mask, single
  stripe, moving block for alignment, voltage modes, init, live extinction
  readout for polarizer alignment.
- **Calibration**: 1 checks (equal-level and extinction), 2 stripe map,
  3 per-stripe phase calibration, 4 verify, and the library of calibrations
  (activate, make default).
- **Shaping**: band, amplitude presets (Gaussian, super-Gaussian, sine,
  notch, ramp, formula) as a transmission mask or an output-spectrum target,
  phase (GDD/TOD/FOD, sine, formula) with a stripe-slope check, preview,
  Apply or closed-loop Optimize, save and load shapes.

## In a FLEX station

```toml
[instruments.shaper]
driver = "flex.remote"
address = "tcp://localhost:29524"
```

Its operations:

| Operation | Does |
|---|---|
| `coverage()` | Where the stripes are, which part is calibrated, where there is light now |
| `measure(avg, low, high, step_nm)` | The spectrum in bins, with peak, centroid, widths and transform limit |
| `spectrum(avg, settle)`, `wavelength()`, `state()` | Read (never refused) |
| `apply_transmission(wavelengths_nm, transmission, outside, gdd, ...)` | An intensity transmission profile in wavelength, with an optional phase; warns where there is no light or no calibration |
| `apply_phase(gdd, tod, fod, lam0, ...)` | A spectral phase at full transmission; refused if the SLM cannot represent it |
| `apply_shape_spec(spec)` | A shape saved by the Shaping tab, open loop, mask mode |
| `apply_shape(amplitude, phase)` | 640 amplitudes and phases through the active calibration |
| `set_levels`, `set_mode`, `init_slm`, `reference_hi` | The SLM directly |
| `connect_slm`, `connect_spectrometer`, `disconnect_…` | Open and close the two parts |
| `set_exposure`, `set_dark`, `load_calibration` | Spectrometer and calibration |

Its safe state is the SLM's off state: every stripe 0, both masks LOW
voltage. Formulas are accepted only in the app, not through the station.

`flex_pulse_shaper.procedures.apply_and_verify` applies a transmission profile
and measures what it achieved, against a spectrum taken at full transmission:

```python
from flex_pulse_shaper.procedures import apply_and_verify


def run(station, cut_nm=700.0):
    return apply_and_verify(station.shaper, [400, cut_nm - 0.1, cut_nm, 1200], [0, 0, 1, 1])
```

The app's routines work in a run script too:

```python
from flex_pulse_shaper.rig import Context, Rig
from flex_pulse_shaper.routines.shaping import run_shape
from flex_pulse_shaper.shapes import ShapeSpec, design


def run(station, low=760, high=860, iterations=3):
    rig = Rig(station.shaper)
    d = design(ShapeSpec(band=(low, high), preset="Gaussian"), rig.pixelmap.wavelength())
    result = run_shape(rig, Context(), d, iterations=iterations)
    return {"rms": result.rms}
```

## Calibrations and data

Everything is kept under FLEX's data folder (`[data] root`, by default
`%LOCALAPPDATA%\flex\data`):

```
pulse-shaper/calibration/            active calibrations (pixelmap.json, phase_LO.npz), loaded at start
pulse-shaper/calibration/history/    every calibration accepted
pulse-shaper/data/<date>/            measurements, saved shapes, session logs
```

The first time, the calibration folder is filled with the calibration this
package ships (`src/flex_pulse_shaper/defaults/`). **On a PC that used the
earlier `pulse-shaper` repository**, copy that repository's `calibration/`
folder, including `history/`, into `pulse-shaper/calibration/` once, so its
newer calibrations are used.

The simulator uses the shipped calibration and keeps its own calibrations in
`pulse-shaper/sim/`; it never writes to the lab's calibration folder.

Calibrate with light through the shaper and the SLM warmed up 30 min
(retardance drifts about 0.6 %/°C). Keep spectral phases smooth:
stripe-to-stripe steps above about 0.5 rad diffract light out of the shaper
(transmission drops to about 0.85 at 1.5 rad/stripe).
