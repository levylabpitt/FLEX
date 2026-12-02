# Architecture

This page describes how FLEX is put together: the layers, what each one is
responsible for, where its code lives, and the decisions behind the design.
The later concept pages cover each layer in detail.

## Purpose

FLEX sits between the people running experiments and the hardware on a lab
bench. It has three jobs:

1. Give every instrument, whatever its connection, the same Python interface.
2. Run measurements and keep a record of them: who, when, with which
   instruments, and where the data file is.
3. Make one PC the owner of the instruments wired to it, so that scripts,
   notebooks, the dashboard and other PCs all reach the hardware the same
   way and under the same rules.

The third job is what separates FLEX v2 from a driver library. A driver
library trusts whoever imports it. A lab PC cannot: several people and
programs use the same bench, runs last longer than the session that started
them, and a mistake in a script can damage a sample. So the rules that
protect the hardware are enforced by the PC that owns it, not by each script.

## The layers

```
┌──────────────────────────────────────────────────────────────────────┐
│ 4  Interfaces     flex CLI · desktop app · dashboard · MCP server    │
├──────────────────────────────────────────────────────────────────────┤
│ 3  Experiments    Experiment · Measurement · Scan                    │
│                   metadata store · data writers · file storage       │
├──────────────────────────────────────────────────────────────────────┤
│ 2  Station        Station · station server · runner · monitor log    │
├──────────────────────────────────────────────────────────────────────┤
│ 1  Devices        Instrument · Parameter · rules                     │
│                   protocol bases (VISA, ZMQ, TCP, serial) · drivers  │
└──────────────────────────────────────────────────────────────────────┘
   Shared by all:   configuration (flex.toml) · component registry ·
                    event bus · logging
```

A layer uses the layers below it and knows nothing about the ones above.
A driver does not know it is being served by a station; the station does not
know what an experiment is; the experiment layer does not know whether it was
started from a notebook, the CLI or the runner.

| Layer | Question it answers | Main objects |
|---|---|---|
| Devices | How do I talk to this instrument, and what is it allowed to do? | `Instrument`, `Parameter`, `@limits`, `@read` |
| Station | Which instruments does this PC own, and who may command them now? | `Station`, `StationServer`, `RunServer` |
| Experiments | What was measured, by whom, and where is the data? | `Experiment`, `Measurement`, `Scan` |
| Interfaces | How does a person, or an AI agent, see and drive all of the above? | `flex` CLI, desktop app, dashboard, MCP server |

## Packages

The code is split into packages only where installation differs. Things that
are always installed together are modules of one package.

| Package | Contents | Installed by default |
|---|---|---|
| `flex-core` | Layers 1, 2 and 4, plus the storage side of layer 3 (metadata stores, data writers) and the shared services | yes |
| `flex-exp` | `Experiment`, `Measurement`, `Scan`, and the LevyLab `CESession` | yes |
| `flex-drivers` | Instrument drivers, one folder per vendor | yes |
| `flex-nextcloud` | Nextcloud file storage | no |
| `flex-asana` | An Asana task per experiment | no |
| `flex-mcp` | MCP server and skill for AI agents | no |
| `flex` | A metapackage that installs the three defaults | yes |

Apps live in their own folder, `apps/`, apart from the framework: each is a
composite instrument together with its desktop program, installed on its own
(the first is `flex-pulse-shaper`). FLEX never imports an app; an app depends
on FLEX and announces itself through entry points. See
[Apps and composite instruments](apps.md).

Optional dependencies are extras of `flex-core`: `[visa]`, `[serial]`,
`[postgres]`, `[tdms]`, and `[app]` for the tray app and dashboard.
`flex-drivers[windows]` adds pythonnet and pywin32 for the Newport and Ophir
drivers.

### Where each module lives

Every module in `flex-core` belongs to exactly one layer.

| Layer | Module | Responsibility |
|---|---|---|
| Devices | `flex.instrument.base` | `Instrument`: name, parameters, operations, limits, safe state |
| | `flex.instrument.parameter` | `Parameter` and its validators |
| | `flex.instrument.rules` | `@limits`, `@read`, `@write` |
| | `flex.instrument.simulated` | A hardware-free instrument for tests |
| | `flex.protocols.*` | One base class per connection type |
| Station | `flex.station` | `Station` and `open_station()` |
| | `flex.server` | The station server |
| | `flex.client` | `RemoteStation`, the proxy for a station server |
| | `flex.runner`, `flex.runchild` | The runner and the process each run executes in |
| | `flex.monitor` | Background logging of parameters to the database |
| | `flex.host` | The one FLEX process of a PC: starts and stops the station, runner and dashboard together |
| Experiments | `flex.metadata` | Record types and the store interface |
| | `flex.db.*` | SQLite and PostgreSQL stores |
| | `flex.data`, `flex.datatypes.*` | File storage, HDF5 and TDMS writers |
| Interfaces | `flex.cli` | The `flex` command |
| | `flex.tray`, `flex.dashboard` | Tray app and web dashboard |
| Shared | `flex.config` | `flex.toml` model and loader |
| | `flex.components` | Short name to class resolution |
| | `flex.events`, `flex.log` | Event bus and logging |
| Compatibility | `flex.inst`, `flex.exp` | FLEX v1 import paths (see [Migrating from v1](../migration-v1-to-v2.md)) |

## Layer 1: devices

A driver is a Python class that inherits its connection from a protocol base
(`VISAInstrument`, `ZMQInstrument`, `TCPInstrument`, `SerialInstrument`) and
adds the instrument's operations as ordinary methods. Scalar quantities that
are read or set can also be declared as *parameters*, which carry a name and
a unit and can be swept and recorded directly.

A driver also states two things about its operations:

- which of them only read (`@read`, or a name that starts with `get`, `read`,
  `is_`, `has_`, `idn`, `help`). Everything else is treated as a write.
- which values are allowed (`@limits(volts=(-10, 10))`, or `vals=` on a
  parameter).

These declarations live on the driver because that is where the knowledge
is. They are checked inside the instrument object, so they hold however the
method is reached. Details are in [Instruments & drivers](instruments.md).

An instrument can also be *composite*: built from other instruments of the
station rather than from a connection, such as a pulse shaper made of an SLM
and a spectrometer. And every driver can offer a simulation of itself, which
`simulate = true` in `flex.toml` puts in its place. Both are described in
[Apps and composite instruments](apps.md).

## Layer 2: the station

A *station* is the set of instruments listed in a PC's `flex.toml`, as live
objects. `flex serve` hosts the station as a server. That is the one process
that holds the connections, and five rules apply to every request it
receives:

1. **Access.** By default it listens on this PC only. With `[server] token`
   set it listens on the network and requires the token.
2. **One command at a time per instrument.** Instruments run in parallel;
   commands to the same instrument queue.
3. **Limits.** The driver's limits and the station's own
   (`[instruments.<name>.limits]`) are checked before anything is sent.
   Clients can call the driver's operations, never its raw transport.
4. **Lease.** While a run is in progress it holds a lease on the station.
   Writes from anyone else are refused; reads are not.
5. **Ownership.** The parts of a composite instrument can be read by anyone
   but changed only through the composite, and they share its queue.

The **runner** is part of the same process. It accepts a script that defines
`run(station, **params)`, executes it in a subprocess, and keeps its source,
parameters, log and result. A run outlives the notebook or terminal that
submitted it. If a run fails, is aborted, or its process dies, the station
puts every instrument in its **safe state**, which is declared per instrument
in the driver or in `flex.toml`.

Scripts and notebooks get the station with `flex.open_station()`. If the
server is running they are connected to it; if not, the instruments are built
in the calling process. The object returned is used the same way in both
cases. Details are in [The station](station.md).

## Layer 3: experiments

An `Experiment` is a session: it records who started it, on which station,
with which instruments, and it owns the log file. A `Measurement` is one data
file plus one record. `Scan` drives one or more sweep axes and records a row
at every point, with cleanup that runs if the scan is interrupted.

Three interfaces keep this layer independent of where data goes:

- `MetadataStore`: SQLite by default, PostgreSQL for a lab database.
- `DataWriter`: HDF5 by default, TDMS for LabVIEW tooling.
- `StorageBackend`: local files by default, Nextcloud as an option.

A failure of the metadata store or of an upload is logged and does not stop
a measurement. The data file on disk is the authoritative record. Details
are in [Experiments & data](experiments.md).

## Layer 4: interfaces

The `flex` command, the desktop app, the dashboard and the MCP server contain
no logic of their own. Each is a client of the layers below: the dashboard's Station tab is a
`RemoteStation`, its Runs tab is a `RunClient`, and `flex experiments` reads
the metadata store. Anything they can do, a script can do with the same
calls. Details are in [Dashboard & CLI](dashboard.md).

The MCP server (`flex-mcp`) is the interface for AI agents. It offers less
than the others on purpose: an agent can read the station and submit runs,
which wait for a person's approval, and nothing else. Details are in
[AI agents](agents.md).

## Shared services

**Configuration.** One file, `flex.toml`, describes a PC: its instruments and
the settings of every service. No file at all is a valid configuration. See
[Configuration](configuration.md).

**Component registry.** The configuration names components by short name
(`"postgres"`, `"tdms"`, `"levylab.lockin"`). `flex.components` resolves a
name to a class through a fixed table of plain dictionaries, one per kind of
component:

```
[data] writer = "hdf5"
   → flex.datatypes:WRITERS["hdf5"]
   → "flex.datatypes.hdf5:HDF5Writer"
   → the class, constructed with the section's remaining keys
```

Registries that belong to optional packages are skipped when the package is
not installed, and the error for a missing component names the package that
provides it. Packages outside the framework, apps among them, add to a
registry through a standard Python entry point (`flex.drivers`), and an app
announces its program through another (`flex.apps`). Nothing registers itself
on import.

**Events.** A small synchronous publish/subscribe bus. Parameter reads and
writes, and the experiment lifecycle, are published on it. Subscriber errors
are logged and never propagate into a measurement.

## A request, end to end

A run calls `station.lockin.set_ao_amplitude(1, 0.01)`:

1. The run's `station` is a `RemoteStation`. The call becomes a JSON-RPC
   request `call {instrument: "lockin", method: "set_ao_amplitude", args: [1, 0.01]}`
   carrying the run's lease.
2. The server checks the token if one is set, that `set_ao_amplitude` is an
   operation of the lock-in driver, and that the request holds the lease,
   since the operation is a write.
3. The request is queued on the lock-in's worker thread.
4. The worker calls the driver method. Limits on its arguments are checked
   first. The driver then sends `setAO_Amplitude` to the lock-in application.
5. The server replies to the run and publishes an `instrument.call` event
   recording what was done.

A notebook that calls the same method goes through the same five steps. With
a run in progress it is refused at step 2.

## Processes and ports on a lab PC

FLEX runs as one process per PC. It holds the station server, the runner
and the dashboard, and each run executes in a subprocess of it.

| Process | Started by | Listens on |
|---|---|---|
| FLEX (`flex serve`, or `flex app` for the same as a desktop app: tray icon, own window, no console) | the user, or Windows startup | 29500 station requests, 29501 station events; 29510 runner, 29511 run events; 8756 dashboard, this PC only |
| One subprocess per run | the runner | nothing |

The station and runner ports are set in `[server]` and `[runner]`, the
dashboard port with `--port`.

The station can be stopped and started inside the process, from the
dashboard or the tray menu, while the dashboard stays up. That is how an
edited `flex.toml` is applied. If the station cannot start, for example
because the configuration lists no instruments, the process keeps running
and the dashboard shows the reason.

## Design decisions

**One owner of the hardware.** Serial and VISA devices accept one connection,
and even where several are possible, two programs commanding one instrument
is how samples get damaged. The station server is the single owner, and
`open_station()` routes everyone to it.

**Rules belong to the station, not to scripts.** Limits, the lease and the
safe state are enforced where the hardware is. A script cannot forget them
or work around them, which matters most when the script was written by
someone new, or generated.

**One wire protocol.** The station server speaks the same JSON-RPC over ZMQ
as the LevyLab LabVIEW Instrument Framework. A FLEX station can be driven by
any Instrument-Framework client, and FLEX drives Instrument-Framework
applications with the same code it uses for its own servers.

**Local and remote look the same.** `RemoteInstrument` is built from the
server's description of the driver, so experiment code does not change when
the instruments move from the notebook's process to the server.

**The event stream is for watching, not for record keeping.** Events can be
dropped without consequence. Data files and the metadata store are the
record.

**No plugin framework.** Registries are dictionaries, components are named
in the configuration, and a private driver needs only a `"module:Class"`
reference. Entry points, Python's own mechanism, are used for the one thing a
dictionary cannot do: finding installed apps.

**Apps beside the framework, not inside it.** A setup with its own program
(a pulse shaper, a microscope) is an app in `apps/`. It works without a
station, and through one when FLEX runs it. The framework does not grow with
each new setup.

## Known limits

- A station controls the instruments of one PC. A run cannot hold leases on
  several stations. An instrument on another PC that speaks ZMQ can still be
  listed by its address.
- Limits check single values. There is no limit on step size or ramp rate.
- `simulate = true` uses the driver's own simulation when it has one (the
  pulse shaper does). Other drivers get a generic stand-in that does not have
  their operations, so it does not dry-run a real script.
- The token is a shared secret sent in clear over the lab network. It keeps
  out accidents and bystanders, not an attacker who can read the traffic.
- Drivers do not define a safe state themselves. It is set per station in
  `flex.toml`, because what is safe depends on what is connected.
- This version has been tested against simulated instruments and fake
  Instrument-Framework servers. The [hardware checklist](../hardware-checklist.md)
  has to be completed on a real station before it replaces v1.
