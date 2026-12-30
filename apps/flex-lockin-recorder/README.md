# Lock-in Recorder

Records the Multichannel Lock-in's live stream to TDMS: lock-in vs time (cooldowns), with
sweeps (I-V curves) taken while it records. It does the work of `Lockin_time.vi` and
`Lockin_sweep.vi`. Needs Multichannel Lock-in 3.11 or later.

PCs on FLEX v1 use [lockin-recorder](https://github.com/levylabpitt/lockin-recorder) instead. Both
use port 29530, so run one at a time.

```powershell
pip install -e apps/flex-lockin-recorder
```

```powershell
flex-lockin-recorder
```

`--sim` uses a simulated lock-in, `--headless` runs without a window, `--port` changes the port.

## In FLEX

```toml
[instruments.recorder]
driver = "flex.remote"
address = "tcp://localhost:29530"
```

```python
from flex_lockin_recorder.procedures import load, run_sweep, sweep

recorder = station.recorder
recorder.configure(folder=r"D:\Data\SA40690H\cooldown", comments="cooldown 1", interval=1)
recorder.set_values({"Insertion": 78})
recorder.start_recording()
iv = load(sweep(recorder, channel=1, start=-0.1, end=0.1, sweep_time=30))   # V, s
run_sweep(recorder, {"sweepTime": 30, "sweepChannels": [                    # as Lockin.set_sweep
    {"Channel": 1, "Start": -0.1, "End": 0.1},
    {"Channel": 2, "Start": 0, "End": 1, "Pattern": "Ramp /\\"}]})
run_sweep(recorder)                                                         # as set in the window
recorder.get_latest()["X1"]
recorder.stop_recording()
```

- During a FLEX run the window shows everything, but its controls wait for the run. A run that fails
  or is aborted stops its sweep; the recording goes on.
- Sweeps stay within 10 V, and within the limits `set_ao_dc.value` and `set_ao.value` of the lock-in
  in this PC's `flex.toml`.
- `start_sweep` and `sweep_output` return at once with the sweep's number; `stop_sweep` stops it.

## The window

It connects to the lock-in on its own and shows live values at once. Choose a folder, then:

- *Start recording* writes the time log. The recorded time is shaded red in the plots.
- *Start sweep* takes an I-V, with or without a recording. One or more outputs ramp together.
  Red text warns that an output is not at the start value and will jump. The patterns are those of the
  lock-in: `/`, `/\`, smooth `_/` and `_/\_`, and a table of values.
- Click a value on the right to plot it on top, Ctrl+click for the bottom plot. Shift adds it to the
  curves that are there.
- The gear of *Live* chooses up to four curves of the same unit for each plot, and what they are plotted
  against. Click a name above a plot to hide its curve. The gear of *Sweep* chooses both axes. The button
  beside each plot copies it as an image.
- *Pause* holds the live plots still. Data is still taken, and recorded if that is on.

*Save a row every* is the rate of the file and *Refresh every*, behind the gear, that of the plots. Each
row is the mean of all samples since the last one. *Stop sweep* saves what was swept, with the property
`Sweep-Stopped`.

The recorder runs in a process of its own. Close the window and choose *Keep going*, or let it crash,
and the recording goes on; open the window again to see it. Its settings and log (`service.log`) are in
`lockin-recorder` in FLEX's data folder.

### Device wiring

With the wiring, set behind either gear, the plots can also show `I` and `V 4T` (from the DC levels), and
the AC conductance and resistance `G 4T`, `R 4T`, `G 2T`, `R 2T` (from X):

| Setting | |
|---|---|
| Current input | Where the current preamp goes |
| V+ and V− input | The voltage leads. Leave V− empty if V+ is already the difference |
| Excitation output | For 2-terminal values. *Auto* takes the only active output at the frequency of the reference |

Set the gains of the preamps in the lock-in, V/A for the current one. It divides its data by them, so the
current arrives in A. The files have the measured channels, and the wiring as the property `<Wiring>`.

### Recording other instruments

*Instruments and parameters...*, then:

1. *Add instrument*: choose a FLEX app on this PC (such as *d-scan app*), which must be running, or a FLEX
   driver and its address. *Any LevyLab app* takes an app without a
   driver, by its command names. *An instrument of a FLEX station* reads through FLEX, for one that only
   one program can open: `tcp://localhost:29500/<name in FLEX>`. A lost connection is made again.
2. *Add parameters*: choose the function, press *Read now*, and tick the values of the reply to record.
   Numbers are saved as numbers, true and false as 1 and 0, and text as a text column.

A parameter that cannot be read is NaN (or empty text) in the file until it is back.

## Files

| | Where | When |
|---|---|---|
| Time log | `<folder>/<name>.000000.tdms` | one file, appended every 5 s |
| Sweep | `<folder>/Sweeps/<name>.000000.tdms` | one file each |

`name` is the Control Experiment device unless you give one. Existing files are never overwritten.
If the columns change, the time log goes on in the next file.

The layout is that of the Transport VIs: group `Data.000000`, `Time` in seconds since 1904 (UTC),
`AO1`, `AI1`, `X1`, `Y1`..., Notes and Control Experiment properties. A second reference is saved as
`X1.Ref2`. In a sweep, `Time` and the extra columns are taken when the data arrives; `Time-Array` has
the time of each point.

The time log's `Event.*` properties list sweeps, missed messages, gaps and read or save errors.
While the lock-in sends nothing, no rows are written. Rows that cannot be saved are kept in memory
and retried.

## Without the app

`Recorder` records from a script of its own:

```python
from flex_drivers.levylab.lockin import Lockin
from flex_drivers.levylab.ppms import PPMS
from flex_lockin_recorder.recorder import Recorder

lockin, ppms = Lockin(), PPMS()
with Recorder(lockin, r"D:\Data\SA40690H\cooldown", interval=1.0) as rec:
    rec.add_column("Temperature", ppms.get_temperature)
    iv = rec.sweep(channel=1, start=-0.1, end=0.1, time=30)
```
