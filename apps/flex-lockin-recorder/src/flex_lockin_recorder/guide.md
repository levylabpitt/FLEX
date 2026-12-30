# The lock-in recorder

The station's recorder (usually named `recorder`) records the Multichannel
Lock-in's live stream to TDMS files: a time log, for as long as it runs, and
sweeps of the lock-in's outputs (I-V curves), taken with or without a time log.
It reads the same lock-in as `station.lockin`, which sets amplitudes,
frequencies and filters.

## Before acting

Call `get_state()` through `read_operation`: whether the lock-in is connected
and receiving, whether it records (`recording`, `path`, `rows`), the outputs'
present levels (`lockin.outputs[].offset`), and the sweep. `get_settings()` has
the folder, file name and rates.

## Translating a request

| Request | What to do |
|---|---|
| "Record the cooldown" | `configure(folder=..., comments=...)`, then `start_recording()`. It goes on after the run, until `stop_recording()` |
| "Take an I-V from -0.1 to 0.1 V" | `sweep(station.recorder, channel, -0.1, 0.1, sweep_time)` in a run; it returns the file's path |
| "Sweep two outputs together" | `run_sweep(station.recorder, config)`, in the format of the lock-in's `set_sweep` |
| "Repeat the last sweep" | `run_sweep(station.recorder)` |
| "What is X1 now?" | `get_latest()["X1"]` |
| "Record the temperature too" | `add_instrument` (`get_drivers` lists what it can connect, FLEX apps too), `read_function` to see the reply, then `add_columns` |
| "Note the insertion with the data" | `set_values({"Insertion": 78})` |

Procedures are imported in the run script:

```python
from flex_lockin_recorder.procedures import load, run_sweep, sweep

iv = load(sweep(station.recorder, channel=1, start=-0.1, end=0.1, sweep_time=30))
```

Ask before guessing:

- **Output, range and time.** A sweep moves the device's voltage. Never invent them.
- **Folder.** Ask if `get_settings()["folder"]` is empty or belongs to another sample.
- **Jumps.** The output goes to the start value at once and stays at the end value.
  If it is not at the start value now, say so, or ramp there with a sweep first.
- **Speed.** The filters delay X and Y by about TC x order. For X against voltage,
  the sweep must be slow compared with that.

Do not change the lock-in's outputs or filters while a sweep runs, and do not
stop a recording you did not start. `poll` and `quit` are for the app's window.

## Checking the result

- `wait_for_sweep` and the procedures raise an error if the sweep failed.
- In a time log, look at the `Event.*` properties for gaps and missed messages.
