# Apps and composite instruments

A setup can be more than one instrument, and can have its own desktop program.
FLEX has two ideas for this: the **composite instrument**, which makes several
instruments of a station one, and the **app**, a program that owns its hardware
and serves it to FLEX.

## Composite instruments

A composite is a driver whose parts are other instruments of the same
station instead of a connection:

```toml
[instruments.source]
driver = "my_lab.source:Source"

[instruments.meter]
driver = "my_lab.meter:Meter"

[instruments.bench]
driver = "my_lab.bench:Bench"
uses = { source = "source", meter = "meter" }
```

The class declares the parts it needs, receives them as keyword arguments,
and registers them:

```python
class Bench(Instrument):
    uses = {"source": Source, "meter": Meter}

    def __init__(self, name="bench", *, source, meter):
        super().__init__(name)
        self.use(source=source, meter=meter)
```

The types in `uses` can be classes or `typing.Protocol` classes marked
`@runtime_checkable`. A protocol names the methods a part must have rather
than a model, so the composite works with any instrument that has them,
including a simulator.

The station treats a composite and its parts as one unit:

| Rule | Why |
|---|---|
| Parts are built first and passed in. A composite whose part failed to load fails too, with the part's error. | Nothing half-built runs |
| A part belongs to one composite. | Two owners would contradict each other |
| Anyone can read a part. Only the composite may change it. | A composite's measurement assumes nobody moved its parts in between |
| A composite and its parts share one worker in the station server. | Its multi-step operations are never interleaved with other commands to them |
| The safe state runs on the composite first, then on its parts. | The composite knows how to stop its parts together |
| Instruments close composites first. | Parts are still open while the composite shuts down |

`describe` reports `uses` and `part_of` for every instrument. The dashboard
shows each part under its composite, with its values but without setters.

## Simulation

Every driver can be replaced with a simulation by `simulate = true`:

```toml
[instruments.dscan]
driver = "sphere.dscan"
simulate = true
```

The station builds the driver's own simulation, `Driver.simulated(name, **options)`,
when it has one, and a generic stand-in otherwise. A composite's simulation
builds its parts itself, so `uses` is not needed when simulating.

## Apps

An app is a desktop program that **owns its hardware and serves it to FLEX**, the
way the LevyLab LabVIEW apps serve the lock-in. It opens the instrument, runs a
small server on a port of its own (`flex.appkit.AppServer`), and shows it in a
window. FLEX's station lists it with the `flex.remote` driver:

```toml
[instruments.piezo]
driver = "flex.remote"
address = "tcp://localhost:29520"
```

| App | Name in `flex apps` | Port (commands / events) |
|---|---|---|
| [PiezoScanner](https://github.com/levylabpitt/FLEX/tree/v2/apps/flex-piezoscanner) | `piezoscanner` | 29520 / 29521 |
| [d-scan](https://github.com/levylabpitt/FLEX/tree/v2/apps/flex-dscan) | `dscan` | 29522 / 29523 |
| [Pulse shaper](https://github.com/levylabpitt/FLEX/tree/v2/apps/flex-pulse-shaper) | `pulse-shaper` | 29524 / 29525 |
| [Lock-in Recorder](https://github.com/levylabpitt/FLEX/tree/v2/apps/flex-lockin-recorder) | `lockin-recorder` | 29530 / 29531 |

Every operation and parameter of the app's instrument appears in FLEX, so runs,
the dashboard and AI agents use the same setup the window shows.

- **Runs.** While a run holds FLEX's station it holds the app's server too: the
  window keeps showing live data, and its changes are refused with the name of
  the run. If FLEX's station disappears holding it, the app's server lets the
  lease run out and makes the instrument safe.
- **Commands queue.** The window works through the app's own server, so its
  commands and FLEX's are never interleaved. (PiezoScanner's window reads its
  engine directly, for the full-rate scope.)
- **Starting and stopping.** An app started after FLEX connects by itself; the
  dashboard's Setup, Apps tab shows which apps run. Quitting an app takes its
  instrument out of FLEX until it runs again, except the Lock-in Recorder: its
  window can close while it records or a run holds it. `--headless` serves without a
  window, `--sim` serves a simulation.

### Installing an app

Apps are not installed with FLEX. From the checkout the installer made:

```powershell
pip install -e "$env:LOCALAPPDATA\flex\src\apps\flex-pulse-shaper"
```

```powershell
flex shortcuts --app pulse-shaper
```

### How FLEX finds an app

Through an entry point in the app's `pyproject.toml`, naming a dict in its package:

```toml
[project.entry-points."flex.apps"]
pulse-shaper = "flex_pulse_shaper:APP"
```

```python
APP = {"title": "Pulse shaper", "description": "...", "module": "flex_pulse_shaper",
       "guide": "guide.md", "port": 29524}
```

The app then appears in `flex apps`, the FLEX tray menu and the dashboard.
`guide` is a Markdown file for AI agents: how a request in the user's words maps
to operations, what to ask when it is ambiguous, and how to check the result.
The MCP server's `guide` tool returns FLEX's guide followed by every app's.

### Operations and procedures

An app's operations take and return plain data (lists, numbers, dicts) and are
short. Anything that takes many steps, such as a calibration or a closed-loop
optimisation, is a procedure: a function that calls the operations, in the
program or in a run script. A long operation would hold the instrument's worker
for minutes, delaying an abort and hiding progress from the run log.

[Write an app](../tutorials/write-an-app.md) generates one built this way.
