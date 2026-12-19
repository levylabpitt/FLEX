# flex-dscan

Pulse measurement and compression with a Sphere Ultrafast Photonics d-scan
(d-Micro and the other d-scan models): a desktop app on FLEX's d-scan driver.

The d-scan has a compressor (a pair of glass wedges on a stage), an SHG
spectrometer and, on some models, a linear spectrometer. The app shows the
linear spectrometer only when the device has one. A d-scan measurement records the SHG
spectrum at a series of wedge positions; the retrieval turns that trace into
the pulse: its spectral phase, its shape in time, and its duration against
the transform limit.

The app owns the device and serves it to FLEX on port 29522, the way the LabVIEW
apps serve the lock-in, so runs, the dashboard and AI agents use the same device
the app shows, and the window keeps working while they do.

## Install

Sphere's library, `dscanpy`, comes as a file from Sphere and is installed
separately: its licence does not allow copying it into this repository.

```powershell
pip install "C:\path\to\dscanpy-26.5.13.845-py3-none-any.whl"
```

```powershell
pip install -e "$env:LOCALAPPDATA\flex\src\apps\flex-dscan"
```

```powershell
flex shortcuts --app dscan
```

Without `dscanpy` the app runs on the simulation (`--sim`) and the driver says
what to install.

## The app

Double-click **d-scan**, or:

```
flex-dscan                      # opens the device, serves it to FLEX on port 29522
flex-dscan --sim                # the simulation, no hardware (served the same way)
flex-dscan --headless           # no window, for overnight runs: serves until Ctrl+C
flex-dscan --port 0             # not served to FLEX
flex-dscan --serial DM240913    # a particular device
flex-dscan --station tcp://pc:29500   # the d-scan of a FLEX station on another PC
flex-dscan --unit insertion     # positions in mm of glass instead of stage mm
```

The window works through the app's own server, so its commands queue with
FLEX's. While a FLEX run holds the d-scan the badge says so, the window keeps
showing live data, and its changes are refused with the name of the run.

| Tab | Shows and does |
|---|---|
| **Live** | Both spectra live, with peak, centroid and FWHM; integration time and averages per spectrometer; dark; shutter |
| **Compressor** | The stage position; moves and jogs; speed; a sweep from one position to another at a set speed; the integrated SHG of the last scan against position, and a button to go to its maximum |
| **d-scan** | Scan range; measure and retrieve, scan only, retrieve again, compress (measure, retrieve, go to maximum SHG), cancel; measured and retrieved traces; spectrum and phase with its fit; the pulse against the transform limit; duration, GDD, TOD, FOD; save |
| **Status & Log** | The device, the wedges, a running task, and the log |

Saved measurements (`.npz` with every array, `.json` with the numbers) and the
session log go to `<FLEX data root>\dscan\<date>\`.

## In a FLEX station

With the app running (it connects by itself when started after FLEX):

```toml
[instruments.dscan]
driver = "flex.remote"
address = "tcp://localhost:29522"
```

Or, with no window, FLEX opens the device itself (the app then works through
the station):

```toml
[instruments.dscan]
driver = "sphere.dscan"
serial_number = "DM240913"       # optional: the first device found otherwise
unit = "stage"                   # the default: mm of stage travel, 0 to 95 on a d-Micro ("insertion": mm of glass)
# linear = false                 # no linear spectrometer (found out from the device otherwise)

[instruments.dscan.safe]         # the driver's own safe state cancels a scan and closes the shutter
```

On a d-Micro the shutter is the stage itself: closing it parks the stage on the
beam block past 95 mm, and moves and scans are refused until it is opened,
which brings the stage back. A dark measurement closes and reopens it on its
own. Sphere recommends positions in stage mm; in mm of glass the d-Micro's
range and speeds look odd.

With no hardware:

```toml
[instruments.dscan]
driver = "sphere.dscan"
simulate = true
```

The simulation computes real d-scan traces: a pulse around 800 nm with some
chirp, and the glass the wedges add over 95 mm of stage travel. Like the
lab's d-Micro, it has no linear spectrometer (`linear = true` adds one), its
shutter parks the stage on the beam block, and moves take the time the speed
gives (up to 4.17 mm/s).

## Scans against another signal

A common measurement reads another instrument, a lock-in's DC channel for
example, against the wedge insertion, or moves the wedges to where that
signal is largest. Both are procedures in `flex_dscan.procedures`, for run
scripts:

```python
import numpy as np

from flex import Experiment
from flex_dscan.procedures import optimize_insertion, scan_insertion


def run(station, start=0.0, stop=95.0, points=96, channel=1):
    def signal():
        return station.lockin.get_lockin_result(channel, "Mean")   # the lock-in's DC value

    with Experiment(name="lock-in DC vs insertion") as exp:
        exp.add_instrument(station.dscan)
        exp.add_instrument(station.lockin)
        with exp.measurement("scan") as m:
            scan = scan_insertion(station.dscan, np.linspace(start, stop, points), signal, measurement=m)
    return scan
```

```python
from flex_dscan.procedures import optimize_insertion


def run(station, channel=1):
    return optimize_insertion(station.dscan, read=lambda: station.lockin.get_lockin_result(channel, "Mean"))
```

`optimize_insertion` scans coarsely, then finely around the best point, fits a
parabola to find the peak between points, moves there and reads once more.
`minimize=True` looks for the smallest value instead. Which lock-in value is
"DC" depends on how the lock-in app is set up; `Mean` is an example.

To move continuously instead of point by point, `sweep` goes to the start at
full speed, then to the end at the speed given, reading the signal on the way
(positions are worked out from the time and the speed, since the stage cannot
be read while it moves). Without `read`, it only moves, for a measurement made
elsewhere:

```python
from flex_dscan.procedures import sweep


def run(station, start=0.0, stop=95.0, speed=0.5, channel=1):
    return sweep(station.dscan, start, stop, speed,
                 read=lambda: station.lockin.get_lockin_result(channel, "Mean"), interval_s=0.05)
```

Long moves run in the d-scan's background (`start_move`, followed with
`task()`), so a slow one never outlasts a station call; the procedures do this
for you (`flex_dscan.procedures.move`).

Other procedures: `measure_pulse` (scan and retrieval, returns the duration,
transform limit, phase fit and maximum SHG position) and `compress` (the same,
then the wedges go to the maximum SHG).

## Layout

```
src/flex_dscan/
  procedures.py    scans against a signal, measure_pulse, compress, wait_for
  gui/             the app: session (worker thread, state), live, compressor, scan, app
  paths.py         where it saves
  guide.md         for AI agents
tests/             on the simulation: procedures, the station, the app in both modes
```

The driver and its simulation are FLEX's: `flex_drivers.sphere.dscan`
and `flex_drivers.sphere.dscan_sim`.
