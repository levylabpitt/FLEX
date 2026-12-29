# The station

A station is the set of instruments wired to one PC. This page covers how a
station is defined, how scripts reach it, the rules its server enforces, and
how runs work.

## Defining a station

The instruments are the `[instruments.*]` tables of the PC's `flex.toml`:

```toml
[lab]
station = "ppms"

[instruments.lockin]
driver  = "levylab.lockin"
address = "tcp://localhost:29170"

[instruments.ppms]
driver  = "levylab.ppms"
address = "tcp://localhost:29270"
```

An instrument that fails to connect does not stop the others from loading.
It is listed with its error in `station.failed`, in `flex serve`'s output and
in the dashboard.

## Reaching the station

```python
import flex

station = flex.open_station()
station.lockin.set_ao_amplitude(1, 0.01)
station.ppms.temperature()
```

`open_station()` connects to this PC's station server when it is running.
When it is not, it builds the instruments in the current process. Either way
the result has the same attributes and methods.

From another PC, give the address and the token:

```python
station = flex.connect("tcp://ppms-pc:29500", token="...")
```

`Station.load()` builds the instruments in the current process regardless of
the server. It is what the server itself uses. If the server is already
running it logs a warning, because the connections it opens are outside the
run lease.

## The station server

`flex serve` starts the server, the runner and the dashboard in one process.
`flex app` is the same process with a tray icon instead of a console.

### Access

Without a token the server and the runner accept connections from this PC
only. Setting one opens both to the network and makes it mandatory:

```toml
[server]
token = "a-long-random-string"
```

Keep the token out of shared configuration files. It is sent unencrypted, so
it protects against mistakes and casual access on a trusted lab network, and
nothing more.

### What a client can do

| Request | Effect |
|---|---|
| `describe` | Instruments, their parameters and operations, limits, the current lease, recent clients |
| `snapshot` | Parameter values of every instrument |
| `get`, `set` | Read or write one parameter |
| `call` | Run one operation of a driver |
| `safe` | Put every instrument, or one, in its safe state |

`call` accepts the operations the driver defines and nothing else. The raw
transport methods of the protocol classes (`call`, `query`, `write`) cannot
be reached through the server: a raw command would bypass every limit
declared on the driver's methods.

### Who is using the station

The server keeps a list of the clients it has heard from in the last ten
minutes. Each entry has the address of the PC the requests came from, a
label, the number of requests and the time of the last one. `describe`
returns the list and the dashboard shows it.

A client labels itself. By default the label is `user@host`; a run is
labelled with its run ID, and the dashboard and the `flex` commands with
their own names. Pass `client="..."` to `flex.connect` to set another.

The list shows recent activity, not open connections. The transport does not
tell a server when a client leaves, so a client that has gone quiet stays
listed until the ten minutes are up. The label is whatever the client sent
and is not verified; the address is.

### Composite instruments

An instrument built from others (`uses = {...}` in `flex.toml`) owns them.
Every client can read a part, but changing it is refused with
"slm is part of shaper: change it through shaper". The composite and its
parts are served by one worker, so the composite's operations are never
interleaved with other commands to its parts. See
[Apps and composite instruments](apps.md).

### Limits

A driver declares limits in code. A station adds its own in `flex.toml`,
which is where sample-specific limits belong:

```toml
[instruments.lockin.limits]
"set_ao_amplitude.value" = [0, 0.1]          # method.argument = [min, max]
"set_ao_function.value"  = ["Sine", "Square"] # or a list of allowed values

[instruments.source.limits]
voltage = [-2, 2]                             # a parameter
```

Station limits are applied on top of the driver's, so they can tighten a
range but not widen it. An entry that names a parameter, method or argument
the instrument does not have stops that instrument from loading. A misspelt
limit must not silently become no limit.

A value outside its limits raises an error and nothing is sent to the
instrument.

### Safe state

The safe state is what an instrument should be left in when nobody is
watching it. It is declared per station:

```toml
[instruments.source.safe]
voltage = 0                  # parameter = value

[instruments.lockin.safe]
set_ao_amplitude = [1, 0]    # method = [arguments]
```

A driver may also implement `safe()` for actions that are always right for
that instrument, such as stopping motion. The station's steps run first, in
the order written, then the driver's `safe()`. Every step is attempted even
if an earlier one fails.

The station applies the safe state in three situations:

- a run failed or was aborted;
- a run's lease expired, which means the runner or the run's process died;
- someone asked for it: `station.safe()`, `flex safe`, or **Make safe** in
  the dashboard.

A composite instrument is made safe before its parts, in the same queue, so
it can stop them together (blank the SLM before anything else, for example).

A request for the safe state is never refused, including during someone
else's run. It queues behind the command the instrument is currently
executing, so an instrument that is blocked in a long operation is made safe
when that operation returns.

### Events

The server publishes events on its second port. `station.subscribe(fn)`
delivers them to a callback.

| Event | Published when |
|---|---|
| `parameter.update` | A parameter was read or written |
| `instrument.call` | A write operation was called; includes its arguments, any error and the client |
| `instrument.safe` | An instrument was put in its safe state; includes any error |

### Background logging

```toml
[instruments.ppms]
driver = "levylab.ppms"
log = ["temperature", "field"]
log_interval = 60
```

The server reads the listed parameters at the given interval and writes each
reading to the `flex_monitor` table: one row per parameter per interval.
Reads and sets made by scripts, runs and the dashboard in between are not
stored there; a measurement's own data file is the record of those. The
timed reads go through the instrument's command queue like any other
request, so a slow read delays whatever is queued behind it. Log cheap
scalar values, and keep the interval long.

Logging is not needed for a parameter to appear in the dashboard. The
dashboard lists every parameter of every instrument and updates a value
whenever anything reads or sets it. Logging adds the regular readings
that keep a value fresh when nothing else is touching the instrument. If a remote database is unreachable the values
are kept in a local file and written once it is back.

## Trying it without hardware

`examples/demo/flex.toml` describes a station of two simulated instruments,
with limits, safe states and background logging:

```
flex serve --config examples/demo/flex.toml
flex run examples/demo/sweep.py --address tcp://localhost:39510
```

The dashboard is then at `http://127.0.0.1:8756`. The demo uses its own
ports, so it can run next to a real station.

## Runs

A run is a script executed by the runner on the station's PC.

```python
# sweep.py
def run(station, points=11):
    for i in range(points):
        station.source.voltage(i * 0.1)
        print(station.lockin.get_ai(1))
    return {"points": points}
```

```
flex run sweep.py -p points=21     # submit and follow the log
flex runs                          # recent runs
flex abort                         # stop the current run
```

A run can also be made to wait for a person's approval before it starts.
By default this applies to runs submitted by an AI agent; see
[AI agents](agents.md#approval).

The runner executes one run at a time, each in its own process. For every
run it keeps a folder under `<data root>/runs/<run id>/` with the script as
submitted, its parameters, its log and its result. The run record also lists
the experiments the script started.

### The lease

When a run starts, the runner takes a lease on the station and passes it to
the script's `station`. For as long as the lease is held:

- writes from the run are accepted;
- writes from anyone else are refused, with a message naming the run;
- reads are accepted from everyone.

The runner renews the lease every ten seconds and releases it when the run
ends. If the runner stops renewing, the lease expires after thirty seconds
and the station applies the safe state. A second run cannot start while one
holds the lease.

### How a run ends

| Outcome | Status | Station afterwards |
|---|---|---|
| Waiting for approval | `pending` | Untouched |
| Rejected | `rejected` | Untouched |
| The script returned | `done` | As the script left it |
| The script raised an error | `failed` | Safe state applied |
| `flex abort` | `aborted` | Script's cleanup runs, then safe state applied |
| The server was stopped | `aborted` | Same as abort |
| The server died | `interrupted` | Safe state applied when the lease expires |

Abort raises `KeyboardInterrupt` in the script, so its `finally` blocks and
a scan's `on_abort` callbacks run and can use the instruments. If the script
has not finished ten seconds later, its process is killed. The safe state is
applied in both cases.

Commands to one instrument queue. If a script is blocked inside a driver
method that takes minutes, its own cleanup calls to that instrument wait for
it too. Start long operations without blocking and poll for completion in
the script.

### From Python

```python
from flex.runner import RunClient

with RunClient("tcp://localhost:29510") as runs:
    record = runs.submit(open("sweep.py").read(), params={"points": 21})
    final = runs.wait(record["id"], on_log=print)
    print(final["status"], final["result"], final["experiments"])
```
