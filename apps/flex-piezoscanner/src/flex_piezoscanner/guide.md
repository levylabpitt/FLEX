# PiezoScanner (`driver = "piezoscanner"`)

A piezo XYZ stage driven by NI DSA cards (two PXIe-4461: 4 analog outputs, 4
inputs) through NI-DAQmx. The outputs drive the piezo amplifier; the inputs
read the signals being imaged (a photodiode's reflection, a lock-in output).
A scan is a raster of the stage under a fixed beam or probe; each pixel is the
mean of every input sample taken across it.

## Units and safety

- Everything is in **volts at the amplifier input**, never in µm. Call
  `info()` first: per axis it gives the safe window (`min_v`, `max_v`) and the
  calibration `position = offset + scale * volts` in `unit` (µm usually).
  `to_volts(axis, position)` and `to_position(axis, volts)` convert. If an axis
  says `calibrated: false`, its µm are a placeholder: say so when you report
  sizes.
- Every program (move, scan, sweep) is checked against the safe windows
  before it plays, and refused if it leaves them. You do not need to clip.
- **Z moves the sample toward or away from the objective or tip.** Never
  move Z far without the user saying so. The safe state stops and holds; it
  does not move.
- One operation at a time. While a scan runs, `move` and the other `start_*`
  are refused; `stop()` ends it.

## Operations

| Want | Call |
|---|---|
| What is there | `info()`, `position()`, `state()` |
| Move | `move(x=..., y=..., z=...)` returns when there (fast: up to 200 V/s). `approach=True` arrives from below (cancels hysteresis) |
| Read the signal here | `read_inputs(seconds=0.05)` (mean, std per input), or the parameter `ai_<input name>` |
| Check a scan | `estimate(...)`: fits the windows? how long? pixel size |
| Scan | `start_scan(plane="XY", center=[f, s], size=[f, s], pixels=128, line_time=0.05, ...)`, then `task()` until `status` is not `running` |
| Z stack | `start_scan(..., stack={"from": 4, "to": 6, "slices": 11})` (XY only) |
| Find a surface / focus | `start_locate("z", start, stop, channel=0, mode="peak")`: result in `task()["result"]` (V); then `move(z=found, approach=True)` |
| Maximise a signal | `start_optimize(channel=0, ranges={"x": 0.2, "y": 0.2, "z": 0.5})` |
| Data | `image(channel, slice)` (rows; None = not measured), `lines(since)` while it runs, `sweeps()` after a sweep or locate. Every scan is saved as HDF5: `task()["path"]` |

`channel` is an input's index or its name (`info()["inputs"]`).

In run scripts, `flex_piezoscanner.procedures` has blocking versions:
`scan(piezo, **kw)`, `locate(piezo, "z", 0, 10, go=True)`,
`optimize(piezo, ...)`, `sweep(...)`, and `scan_series(piezo, set_value,
values, **scan_kw)` for one scan at each value of something else (a gate
voltage, a temperature).

## Choosing scan settings

- `center`, `size` are on (fast, slow) of the plane: XY is (x, y), XZ is (x, z),
  YZ is (y, z). Default: the current position and a quarter of the travel.
- `pixels`: one number or `[n_fast, n_slow]`. Pixel size = size / pixels; from
  the calibration, compare it with the beam spot or the feature asked about.
- `line_time` (s per line, acquired part only): longer = more samples per pixel
  = less noise (√N), and less smearing from the stage lagging. 0.02 to 0.2 s is
  typical. Total time ≈ `estimate()["seconds"]`: tell the user before a long
  scan.
- `mode`: `raster` (default, robust), `meander` (about 2× faster; alternate
  lines shear unless `lag` is tuned), `step` (no motion blur; give `dwell` s per
  pixel; slow).
- `angle` (deg, XY): turns the fast axis to follow a feature.

## Common requests

- *"Take an image of the area here, 20 µm wide"*: convert 20 µm to V on x and y
  with `to_volts` differences (or size_v = 20 / scale), `estimate`, then
  `scan`.
- *"Focus"* / *"find the surface"*: `locate(piezo, "z", lo, hi, mode="peak", go=True)`
  on the reflection, over a range the user gives or the whole Z window if they
  agree.
- *"Image vs gate voltage"*: `scan_series(piezo, station.<source>.voltage,
  values, ...)`; check the source's limits first.

## Checking the result

`task()["status"]` is `done` with `result.completed` true for a full scan;
`stopped` keeps every finished line in the file. Look at `image()`: a constant
image or all None means the signal or the region is wrong. Report the file
path.
