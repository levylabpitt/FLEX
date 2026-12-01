# Experiments & data

This layer records what was measured. An `Experiment` is a session, a
`Measurement` is one data file, and a `Scan` is a measurement driven by one
or more sweeps.

## Experiment

```python
import flex
from flex import Experiment

station = flex.open_station()

with Experiment("jane", name="sample B cooldown") as exp:
    exp.add_instrument(station.lockin)
    exp.note("sample B, 4 K")
    ...
```

Creating an experiment:

- assigns an ID of the form `YYYYMMDDHHMMSS-xxxx`, which sorts by time;
- opens a log file for the session;
- writes a record with the user, station, host, FLEX version and the active
  configuration;
- notifies the comms backend, if one is configured.

Leaving the `with` block, or calling `exp.end()`, records the end time.

Instruments are attached in one of three ways:

| Call | Use |
|---|---|
| `exp.add_instrument(station.lockin)` | An instrument of the station. The usual case. |
| `exp.add(SR7270, "lockin", serial="12345")` | Build an instrument that is not in `flex.toml` |
| `exp.load_instruments()` | Build every `[instruments.*]` entry in this process, when no station server is running |

Each attached instrument is recorded with its driver class and address, and
is then available as `exp.<name>`. `exp.get(Temperature)` returns the
instrument that provides a capability.

In Jupyter, an experiment shows a summary card that updates as instruments
are added, and every executed cell is recorded in `flex_cells` so the code
behind a dataset can be recovered. Pass `cell_log=False` to turn that off.

When the script was started by the runner, `exp.run_id` holds the run's ID
and the run record lists the experiment. See [The station](station.md#runs).

## Measurement

`exp.measurement(name)` returns a context manager that owns one data file.

```python
with exp.measurement("IV curve") as m:
    for v in voltages:
        source.voltage(v)
        m.add_row(voltage=v, current=source.measure_current())
```

There are two ways to record rows, and they can be mixed:

- `add_row(**values)` records the values you pass.
- `register(*parameters, **named)` declares what to read, and
  `read_point(**setpoints)` reads all of it and records the row.

The columns are fixed by the first row. `add_array(name, data)` stores an
array of any shape, such as a spectrum or an image. `add_note(text)`
attaches a note.

When the block is entered, the writer opens the file and stores the
experiment and measurement IDs, the user, the start time and a snapshot of
every instrument in it.

When the block is left, for any reason, these steps run in order:

1. The writer closes the file.
2. The storage backend finalizes it. A remote backend uploads at this point.
3. The record is updated with the end time, the file location, the row
   count, and an `aborted` flag if the block was left by an exception.
4. `measurement.end` or `measurement.abort` is emitted.

Files are always written locally first. A network failure during a
measurement cannot affect the data being written; if the upload in step 2
fails, the record points to the local file.

## Scan and sweep

`sweep(target, values, delay=...)` describes one axis: what to set, the
values, and how long to wait after each set. The target is a `Parameter` or
any function of one argument. `Scan` runs one or more axes as a grid, with
the first axis outermost, and records a row at every point.

```python
Scan(sweep(gate, np.linspace(0, 1, 101), delay=0.01)) \
    .measure(lockin.x, lockin.y) \
    .each(update_plot) \
    .on_abort(lambda: gate(0)) \
    .run(exp, name="gate sweep")
```

| Method | Purpose |
|---|---|
| `measure(*parameters, **named)` | What to record at each point. Named entries can be functions. |
| `each(fn)` | Called with the row after every point, for live plots or checks |
| `on_abort(fn)` | Cleanup to run if the scan is interrupted |
| `run(exp, name=...)` | Run the scan as a new measurement and return it |

If a scan is interrupted, by Ctrl-C, an abort, or an error, the `on_abort`
callbacks run first. Then the measurement is closed as described above, and
only then does the interruption continue to the caller. An error in one
callback is logged and the others still run.

`on_abort` is the script's own cleanup. The station's
[safe state](station.md#safe-state) is applied after it when the scan was
part of a run, and does not depend on the script.

## Where files are written

Everything is written under `[data] root`, which defaults to the per-user
data directory (`%LOCALAPPDATA%/flex/data` on Windows):

```
{root}/{year}/{experiment_id}/experiment.log
{root}/{year}/{experiment_id}/{measurement_id}.h5
{root}/runs/{run_id}/                 script, parameters, log, result
```

A remote storage backend chooses its own final location. The measurement
record always holds the location of the file.

## Records

The metadata store keeps one table per kind of record. All table names start
with `flex_`, so they can share a database with other tables.

| Table | One row per |
|---|---|
| `flex_experiments` | Experiment: user, name, times, station, host, version, configuration |
| `flex_measurements` | Measurement: times, aborted flag, format, row count, file location |
| `flex_instruments` | Instrument attached to an experiment: name, driver, address |
| `flex_notes` | Note on an experiment or measurement |
| `flex_cells` | Executed Jupyter cell |
| `flex_logs` | Log line, only when `[logs] mirror_to_db = true` |
| `flex_monitor` | Parameter value logged by the station in the background |

`flex experiments`, `flex measurements <id>` and the dashboard read these
tables.

If the store is unreachable or a write fails, the failure is logged and the
experiment continues. Set `[exp] strict_metadata = true` to make it stop
instead.

## Notifications

`[comms] backend` names a service to notify when an experiment starts and
ends. The `flex-asana` package provides `"asana"`, which creates a task per
experiment and fills in the end time when it finishes. A missing token or an
unreachable service is logged and never stops an experiment.
`Experiment(..., notify=False)` skips the notification for one experiment.

## Hooks and events

An experiment emits these events: `experiment.start`, `experiment.end`,
`measurement.start`, `measurement.end`, `measurement.abort`, `note.added`,
`instrument.added`.

A hook is a function `fn(event, experiment, **payload)` named in the
configuration:

```toml
[hooks]
on_experiment_end = ["some_package.hooks:notify"]
```

A hook that raises, or that cannot be loaded, is logged and ignored.

## CESession

`CESession` is an `Experiment` for the LevyLab setup. It takes its
instruments from the LabVIEW Configure Experiments file instead of from
`flex.toml`: it reads `Control Experiment.json`, finds the driver for each
entry's LabVIEW class, and connects it. `exp.update()` reads the file again
and connects anything that was added.

Everything after that, measurements, scans, records and hooks, works as for
any experiment. Examples are in the [LevyLab guide](../levylab.md).
