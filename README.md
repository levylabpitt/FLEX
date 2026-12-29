# FLEX: Framework for Laboratory EXperiments

![](/docs/flex-logo-v2.png)

Every lab has a script only one student understands, an instrument nobody
dares touch, and a data file called `final_v3_really.h5`.

FLEX replaces all three: one Python interface for every instrument, a
station on each lab PC that won't go past the limits you set, and a record
of every run.

Tired of writing code? Meet ELVIS, FLEX's lab assistant. Describe the
experiment in your favorite AI tool, and ELVIS writes the script and runs it
once you approve.

## Install

Windows, with Python 3.11+ and Git installed (`winget install
Python.Python.3.12` and `winget install Git.Git`). In PowerShell:

```powershell
irm https://raw.githubusercontent.com/levylabpitt/FLEX/v2/install.ps1 | iex
```

This clones the repository to `%LOCALAPPDATA%\flex\src`, installs FLEX into
that Python, and puts a FLEX shortcut in the Start Menu and on the Desktop.
Start FLEX from the shortcut, or with `pythonw -m flex app`. Run the same
command again to update.

## A first experiment

This runs without hardware or configuration:

```python
from flex import Experiment, Scan, sweep, SimulatedInstrument
import numpy as np

with Experiment("jane") as exp:
    sim = exp.add(SimulatedInstrument, "demo")
    gate = sim.add_sim_parameter("gate", unit="V")
    x = sim.add_sim_parameter("x", initial=0.5, unit="V")

    Scan(sweep(gate, np.linspace(0, 1, 101), delay=0.01)) \
        .measure(x) \
        .on_abort(lambda: gate(0)) \
        .run(exp, name="gate sweep")
```

The data is written to an HDF5 file, the record of who ran what and when to
a SQLite database, and a log file is kept per experiment, all under your
user data directory. If the sweep is interrupted, the gate is returned to
zero and the file is closed properly.

## On a lab PC

Describe the PC's instruments once, in `flex.toml`:

```toml
[instruments.lockin]
driver  = "levylab.lockin"
address = "tcp://localhost:29170"

[instruments.lockin.limits]
"set_ao_amplitude.value" = [0, 0.1]

[instruments.lockin.safe]
set_ao_amplitude = [1, 0]
```

Start FLEX on that PC (`flex serve` in a terminal, or `flex app` for the
same behind a tray icon) and use the station from any script or notebook:

```python
import flex

station = flex.open_station()
station.lockin.set_ao_amplitude(1, 0.01)
```

The station is the one process that holds the instruments. It checks every
value against the limits before sending it, lets a running script lock out
other writers, and returns the instruments to their safe state if a run
fails or is aborted.

Long measurements are handed to the station's runner, so they continue after
the notebook or terminal that started them is closed:

```
flex run sweep.py -p points=50     # submit a script and follow its log
flex runs                          # recent runs
flex abort                         # stop the current run
flex safe                          # everything to its safe state
```

## How it is organised

| Layer | Does | Package |
|---|---|---|
| Interfaces | `flex` command, tray app, dashboard | `flex-core` |
| Experiments | `Experiment`, `Measurement`, `Scan`, records, data files | `flex-exp`, `flex-core` |
| Station | Owns a PC's instruments; limits, run lease, safe state, runner | `flex-core` |
| Devices | `Instrument`, `Parameter`, connection types, drivers | `flex-core`, `flex-drivers` |

Each layer uses only the ones below it.
[docs/concepts/architecture.md](docs/concepts/architecture.md) explains the
design and each layer in turn.

Optional packages: `flex-nextcloud` (file storage), `flex-asana` (a task
per experiment) and `flex-mcp` (AI agents, below).

Setups with their own program live in `apps/`. Each app owns its hardware and
serves it to FLEX: [PiezoScanner](apps/flex-piezoscanner/README.md),
[the d-scan](apps/flex-dscan/README.md),
[the pulse shaper](apps/flex-pulse-shaper/README.md) and
[the Lock-in Recorder](apps/flex-lockin-recorder/README.md); see
[Apps and composite instruments](docs/concepts/apps.md). Optional dependencies are extras of `flex-core`: `[visa]`,
`[serial]`, `[postgres]`, `[tdms]`, `[app]`.

## ELVIS: describing an experiment to an AI

ELVIS, the Experimental Lab Virtual Intelligence System, is FLEX's AI
assistant. It runs in Claude or any other MCP client: it reads the station,
writes the run script for a measurement you describe, and submits it. The
run waits until a person has read the script and approved it in the
dashboard. ELVIS cannot set anything directly, and the station's limits and
safe state apply to its runs as to any other.

```powershell
pip install -e packages/flex-mcp
claude mcp add elvis -- flex-mcp
```

See [docs/concepts/agents.md](docs/concepts/agents.md).

## Writing a driver

Inherit from the class that matches the connection, and state the limits:

```python
from flex import VISAInstrument, limits

class Keithley2400(VISAInstrument):
    def __init__(self, name="k2400", resource="GPIB0::24::INSTR", **kwargs):
        super().__init__(name, resource, **kwargs)
        self.voltage = self.add_parameter(
            "voltage", get_cmd="SOUR:VOLT?", set_cmd="SOUR:VOLT {}",
            get_parser=float, unit="V",
        )

    @limits(amps=(0, 1))
    def set_compliance(self, amps: float) -> None:
        self.write(f"SENS:CURR:PROT {amps}")
```

See [docs/tutorials/write-a-driver.md](docs/tutorials/write-a-driver.md).

## Coming from FLEX v1

v1 remains on the `main` branch. v1 scripts run on v2 without changes: the
old import paths and method names are still accepted. See
[docs/migration-v1-to-v2.md](docs/migration-v1-to-v2.md) for what differs.

## Documentation

| | |
|---|---|
| [Quickstart](docs/quickstart.md) | Install and run a first experiment |
| [Architecture](docs/concepts/architecture.md) | The layers and the reasons for them |
| [Instruments & drivers](docs/concepts/instruments.md) | Drivers, parameters, limits |
| [The station](docs/concepts/station.md) | The server, its rules, runs |
| [AI agents](docs/concepts/agents.md) | The MCP server, the skill, approval |
| [Apps](docs/concepts/apps.md) | Composite instruments, simulation, apps with their own program |
| [Experiments & data](docs/concepts/experiments.md) | Records and data files |
| [Configuration](docs/concepts/configuration.md) | `flex.toml` |
| [CLI reference](docs/reference/cli.md) | Every `flex` command |

## Development

The repository is a [uv](https://docs.astral.sh/uv/) workspace:

```
uv sync
uv run pytest packages
uv run ruff check packages
```

## Author

Pubudu Wijesinghe

## License

MIT. See [LICENSE](LICENSE).
