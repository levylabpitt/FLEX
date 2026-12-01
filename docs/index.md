# FLEX

![FLEX](flex-logo-v2.png){ .flex-cover }

**Framework for Laboratory EXperiments** — a modular Python platform for
running laboratory experiments: instrument control, autonomous sweeps, data
files, experiment records, and lab-specific integrations, with one-command
setup for new users.

```powershell
irm https://raw.githubusercontent.com/levylabpitt/FLEX/v2/install.ps1 | iex
```

```python
from flex import Experiment, Scan, sweep, SimulatedInstrument
import numpy as np

with Experiment("jane") as exp:
    sim = exp.add(SimulatedInstrument, "demo")
    gate = sim.add_sim_parameter("gate", unit="V")
    x = sim.add_sim_parameter("x", initial=0.5, unit="V")

    Scan(sweep(gate, np.linspace(0, 1, 101), delay=0.01)) \
        .measure(sim.parameters["x"]) \
        .on_abort(lambda: gate(0)) \
        .run(exp, name="gate sweep")
```

That's a complete, autonomous, safely-abortable experiment: data lands in an
HDF5 file, metadata in SQLite, and a per-experiment log file — all under your
user data directory, no configuration needed. Swap `SimulatedInstrument` for
a real one to run it on hardware.

## Where to go

- **[Quickstart](quickstart.md)** — install and run your first experiment in
  five minutes.
- **[Concepts](concepts/architecture.md)**: the architecture and each of its
  layers: instruments, the station, experiments, configuration, the dashboard.
- **[Tutorials](tutorials/write-a-driver.md)** — write a driver, set up a
  LevyLab station.
- **[Reference](reference/drivers/index.md)** — every driver and integration,
  generated from the code.
- **[Migrating from v1](migration-v1-to-v2.md)**: v1 scripts run on v2
  unchanged; this page lists what differs and maps v1 names to v2.

## The short version

| You want to… | FLEX gives you |
|---|---|
| talk to an instrument | `VISAInstrument` / `ZMQInstrument` / `TCPInstrument` / `SerialInstrument` base classes, and a [catalog of ready drivers](reference/drivers/index.md) |
| run a sweep safely | `Scan` + `sweep`: Ctrl-C finalizes the file, marks the measurement aborted, runs your cleanup |
| keep records | every experiment and measurement is recorded (SQLite by default, PostgreSQL for labs) |
| share a lab setup | one [flex.toml](concepts/configuration.md) per PC: services + instruments in a single file |
| protect the hardware | [limits](concepts/station.md#limits) per driver and per station, a run lease, and a [safe state](concepts/station.md#safe-state) applied when a run fails |
| run scripts unattended | `flex run script.py` hands a script to the PC's runner; it outlives your session |
| manage it all visually | `flex app` — a tray icon that runs the station and serves the [dashboard](concepts/dashboard.md): live instruments, runs, config, drivers, experiments |
