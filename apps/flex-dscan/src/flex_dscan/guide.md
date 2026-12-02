# The d-scan

The station's d-scan (driver `sphere.dscan`, usually named `dscan`) measures
and compresses ultrashort pulses. It has a compressor, a pair of glass wedges
on a stage (`position_mm`, in mm of stage travel when `state()["unit"]` is
"stage", in mm of glass when it is "insertion"), an SHG spectrometer and, if
`state()["has_linear"]`, a linear spectrometer. A d-scan records the SHG spectrum at a series of wedge
positions; the retrieval turns that trace into the pulse.

## Before acting

Call `state()` through `read_operation`. It gives the wedge position and range
(`full_range_mm`), the scan range, both spectrometers' settings, whether a
dark is needed, and `task`: a scan or retrieval in progress. Do not start
another while one runs.

## Translating a request

| Request | What to do |
|---|---|
| "Measure the pulse" / "how long is the pulse" | `measure_pulse(station.dscan)` in a run; report duration, transform limit, their ratio, GDD/TOD, and the retrieval error |
| "Compress the pulse" | `compress(station.dscan)`: measures, then moves the wedges to the maximum SHG; report the duration and the new position |
| "Move the wedges to 1.8 mm" | `station.dscan.move_to(1.8)`; refused outside `full_range_mm` |
| "Scan the lock-in DC against insertion" | `scan_insertion(station.dscan, positions, read)` with `read` reading the lock-in |
| "Put the wedges where the lock-in signal is largest" | `optimize_insertion(station.dscan, read=...)` |
| "Sweep from 10 to 80 mm at 0.5 mm/s while I measure" | `sweep(station.dscan, 10, 80, 0.5)`, with `read=` to record a signal on the way |
| "Block the beam" | `station.dscan.close_shutter()`; moves and scans are refused until `open_shutter()`, which brings the stage back |
| "Show me the spectrum" | `spectrum("shg")`, or `spectrum("linear")` if there is one; the retrieved fundamental spectrum is in `retrieval_result()`; summarise peak, centroid and width rather than pasting the arrays |

Procedures are imported from `flex_dscan.procedures` in the run script:

```python
from flex_dscan.procedures import compress, measure_pulse, move, optimize_insertion, scan_insertion, sweep
```

For a signal from another instrument, `read` is a function returning one
number. For the LevyLab lock-in, the DC value of input `channel` is
`station.lockin.get_lockin_result(channel, "Mean")`; ask the user which channel,
and which value, if the request does not say.

Ask before guessing:

- **Range.** A scan against another signal needs a range and a number of
  points. Default to the whole wedge range in about 41 points, and say so.
- **Settling.** If the signal is slow (a lock-in with a long time constant),
  `settle_s` must be several time constants. Ask for it, or read it from the
  lock-in's settings.
- **"Compress" with another signal.** If the user means "maximise my signal",
  use `optimize_insertion`, not `compress` (which maximises SHG).

## Checking the result

- `measure_pulse` and `compress` return `retrieval_error`. Above about 0.05
  the retrieval is doubtful: say so, and suggest a dark, a longer scan or more
  iterations.
- `ratio_to_tl` close to 1 means the pulse is close to transform-limited.
- `optimize_insertion` returns `found_by` ("parabola fit" or "best point") and
  `value_at_best`; compare that with the coarse scan's values and report both.
- If `state()["needs_dark"]` is true, measurements are offset: say so, and ask
  the user to block the beam for a dark (`measure_dark()`), since you cannot.

## Limits

- Moves are refused outside the wedge range, and while a scan or retrieval
  runs.
- The station's safe state cancels a running scan and closes the shutter. It
  never moves the wedges.
- On a d-Micro the stage covers 0 to 95 mm at up to about 4.2 mm/s: a full move
  takes over 20 s. Use `move()` from the procedures (or `start_move()` and
  `task()`), not `move_to()`, for long moves.
- A scan takes tens of seconds and a retrieval a few to tens of seconds. In a
  run, procedures wait for them; poll `task()` if you start one yourself.
