# flex-pulse-shaper

Control of the lab's 4f pulse shaper:

    input -> polarizer -> grating -> OAPM -> SLM (Jenoptik SLM-S640d) -> OAPM -> grating -> polarizer -> ASEQ spectrometer

Polarizers parallel (both horizontal); the SLM's two masks sit at ±45°.

The package is a desktop app and a FLEX instrument. The app opens the SLM and the
spectrometer and serves the shaper to FLEX on port 29524, the way the LabVIEW
apps serve the lock-in, so runs, the FLEX dashboard and AI agents use the same
shaper the app shows, and the window keeps working while they do.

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

## The app

Double-click **Pulse shaper**, or:

```
flex-pulse-shaper                  # opens the SLM and spectrometer, serves the shaper on port 29524
flex-pulse-shaper --sim            # simulated instruments, no hardware (served the same way)
flex-pulse-shaper --headless       # no window, for overnight runs: serves until Ctrl+C
flex-pulse-shaper --port 0         # not served: the window opens the parts itself
flex-pulse-shaper --station tcp://pc:29500   # the shaper of a FLEX station on another PC
```

The window works through the app's own server, so its commands queue with
FLEX's. A **FLEX** badge beside the status chips shows whether FLEX is
connected; while a FLEX run holds the shaper the live spectrum continues and
changes from the window are refused with the name of the run.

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

With the app running (it connects by itself when started after FLEX):

```toml
[instruments.shaper]
driver = "flex.remote"
address = "tcp://localhost:29524"
```

The served shaper also has `connect_spectrometer`, `connect_slm` and their
`disconnect_` counterparts, which the window's Connect buttons use.

Or, with no window, FLEX opens the parts itself (the app then works through the
station):

```toml
[instruments.slm]
driver = "jenoptik.slm_s640d"

[instruments.spectrometer]
driver = "aseq.spectrometer"

[instruments.shaper]
driver = "pulse_shaper"
uses = { slm = "slm", spectrometer = "spectrometer" }
```

or, with no hardware:

```toml
[instruments.shaper]
driver = "pulse_shaper"
simulate = true
```

The shaper owns the SLM and the spectrometer: everyone can read them, and
they are changed through the shaper. Its operations:

| Operation | Does |
|---|---|
| `coverage()` | Where the stripes are, which part is calibrated, where there is light now |
| `measure(avg, low, high, step_nm)` | The spectrum in bins, with peak, centroid, widths and transform limit |
| `spectrum(avg, settle)`, `wavelength()`, `state()`, `stripe_wavelengths()` | Read (never refused) |
| `apply_transmission(wavelengths_nm, transmission, outside, gdd, ...)` | An intensity transmission profile in wavelength, with an optional phase; warns where there is no light or no calibration |
| `apply_phase(gdd, tod, fod, lam0, ...)` | A spectral phase at full transmission; refused if the SLM cannot represent it |
| `apply_shape_spec(spec)` | A shape saved by the Shaping tab, open loop, mask mode |
| `apply_shape(amplitude, phase)` | 640 amplitudes and phases through the active calibration |
| `set_levels`, `set_mode`, `init_slm`, `reference_hi` | The SLM directly |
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

## Describing a shape to an AI

With FLEX's MCP server, an assistant can shape the pulse from a description:
"filter out everything below 760 nm", "a Gaussian transmission around 800 nm,
20 nm wide", "add 500 fs² of GDD". The package ships a guide for agents
(`src/flex_pulse_shaper/guide.md`), which the MCP server's `guide` tool hands
to the assistant: check `coverage()` first, translate the request into an
intensity transmission profile, ask when "Gaussian" could mean the mask or
the output spectrum, and report the measured result with `apply_and_verify`.
Every run waits for your approval in the FLEX dashboard.

In a run script, the app's routines also work on the station's shaper unchanged:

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

## Layout

```
src/flex_pulse_shaper/
  instrument.py    the shaper (PulseShaper): its operations and its state
  hardware.py      what it does with the SLM and the spectrometer (private to it)
  rig.py           the app's view of a PulseShaper, its own or a station's: arrays, local binning
  station.py       finding the station's shaper
  procedures.py    apply_and_verify, for run scripts and AI agents
  dualmask.py      amplitude/phase <-> mask levels, stripe map, calibrations (pure numpy)
  shapes.py        amplitude presets and phase specification (pure numpy)
  routines/        calibration and shaping routines, shared by the app and the scripts
  sim.py           the simulated SLM and spectrometer, sharing one optical model
  gui/             the app (PySide6 + pyqtgraph)
  paths.py         where calibrations and data are kept
  defaults/        the shipped calibration
  factory_cal/     Jenoptik's factory curves for this SLM
scripts/           command-line versions of the routines (all accept --sim)
tests/             the instrument, the station and the app, on the simulator
```

The app always works on a `PulseShaper`: on its own it makes one and
attaches the SLM and spectrometer as they connect; through FLEX it uses the
station's. The window and the routines are the same code in both cases. The
SLM and spectrometer drivers are FLEX's (`flex_drivers.jenoptik`,
`flex_drivers.aseq`).

## Scripts

```
uv run apps/flex-pulse-shaper/scripts/test_spectrometer.py --live
uv run apps/flex-pulse-shaper/scripts/system_test.py [--accept]
uv run apps/flex-pulse-shaper/scripts/calibrate_phase.py [--threshold 5]
uv run apps/flex-pulse-shaper/scripts/amplitude_shape_demo.py
uv run apps/flex-pulse-shaper/scripts/sine_shape_demo.py --periods 5
uv run apps/flex-pulse-shaper/scripts/gui_smoke.py      # headless, screenshots of every tab
```

From Python, on its own (with FLEX running the shaper, use `Rig(flex.open_station().shaper)`):

```python
from flex_pulse_shaper.rig import open_rig

with open_rig() as rig:                    # connects, loads the active calibration, inits the SLM
    rig.apply_shape(amplitude, phase)      # 640 values each (0..1, rad)
```

## Tests

```
uv run pytest apps/flex-pulse-shaper
```

They run on the simulator: the instrument alone, in a station, the app on its
own and through a station, and what happens during a run.
