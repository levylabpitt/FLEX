# Configuration

One file, `flex.toml`, describes a PC's FLEX setup: the instruments wired to
it and the settings of every service. Every section is optional. With no
file at all FLEX records metadata in SQLite, writes HDF5 data files, and
keeps everything under the user data directory.

## Which file is used

The active configuration is the first of these that exists:

1. a path given explicitly (`Experiment(config=...)`, `flex serve --config`)
2. the file named by `$FLEX_CONFIG`
3. `./flex.toml` in the current directory
4. `%LOCALAPPDATA%/flex/config.toml`
5. built-in defaults

A `flex.toml` in the current directory takes precedence over the per-user
file, so a project folder can carry its own complete configuration.

`flex config show` prints the active configuration and where it came from.
`flex config validate <path>` checks a file against the schema and confirms
that every component and driver it names can be loaded.

## Sections

| Section | Sets | Default |
|---|---|---|
| `[lab]` | `name`, and `station`, a label recorded on every experiment | empty |
| `[instruments.<name>]` | One instrument of this PC | none |
| `[server]` | `port` of the station server, `token` | 29500, no token |
| `[runner]` | `enabled`, `port`, `call_timeout`, `approval` (which runs wait for a person; see [AI agents](agents.md#approval)) | on, 29510, 120 s, `["mcp"]` |
| `[db]` | `backend` of the metadata store, plus its options | `sqlite` |
| `[data]` | `writer` for data files, `root` folder | `hdf5`, user data directory |
| `[storage]` | `backend` for finished files, plus its options | `local` |
| `[comms]` | `backend` for notifications, plus its options | `none` |
| `[exp]` | `strict_metadata`: stop an experiment if the store fails | off |
| `[logs]` | `mirror_to_db`, `level` | off, `WARNING` |
| `[hooks]` | Functions to call on experiment events | none |

In `[db]`, `[data]`, `[storage]` and `[comms]`, the keys FLEX does not use
itself are passed to the component named by `backend` or `writer`.

## Instruments

```toml
[instruments.lockin]
driver  = "levylab.lockin"
address = "tcp://localhost:29170"
```

| Key | Meaning |
|---|---|
| `driver` | A catalog name (`"srs.sr7270"`) or a `"module:Class"` reference |
| `address` | Passed to the driver after the instrument name |
| `uses` | For a composite instrument, the instruments it is built from: `{slot = "instrument"}` |
| `limits` | Station limits on parameters and method arguments |
| `safe` | The instrument's safe state |
| `log`, `log_interval` | Parameters the station server logs, and how often in seconds |
| `simulate` | Replace the instrument with its driver's simulation (a generic stand-in if it has none) |
| anything else | Passed to the driver's constructor as a keyword argument |

`limits`, `safe` and `log` are described in [The station](station.md).

The entries are specific to a machine. A lab keeps the shared service
settings in an example file (see
[examples/levylab.toml](https://github.com/levylabpitt/flex/blob/v2/examples/levylab.toml))
and each PC adds its own instruments.

A complete entry:

```toml
[instruments.source]
driver  = "my_drivers.acme:Acme4000"
address = "GPIB0::24::INSTR"
timeout = 10                       # a constructor argument of the driver
log = ["voltage"]
log_interval = 30

[instruments.source.limits]
voltage = [-2, 2]
"set_compliance.amps" = [0, 0.01]

[instruments.source.safe]
voltage = 0
```

## Network access

```toml
[server]
port  = 29500
token = "a-long-random-string"
```

With no token, the station server and the runner accept connections from
this PC only. With a token they listen on the network and every request must
carry it. One token covers both.

Put the token in the PC's own configuration file, not in a file that is
committed or shared.

## Services

**Metadata store.** `backend = "sqlite"` keeps a database file under the
data root. `backend = "postgres"` takes a `dsn` and creates its tables with
a `flex_` prefix.

**Data files.** `writer = "hdf5"` or `writer = "tdms"`. `root` is the folder
where experiments, run records and logs are written.

**Storage.** `backend = "local"` leaves files where they were written.
`backend = "nextcloud"` uploads each file when its measurement ends and
needs the `flex-nextcloud` package. The password is read from
`NEXTCLOUD_PASSWORD`.

**Comms.** `backend = "asana"` creates a task per experiment and needs the
`flex-asana` package. The token is read from `ASANA_ACCESS_TOKEN`.

**Hooks.** A list of functions per event, each given as `"module:function"`:

```toml
[hooks]
on_experiment_start = ["my_lab.hooks:check_user"]
```

A hook that raises is logged and does not stop the experiment.

Optional components are installed from the same checkout as FLEX:

```powershell
$src = "$env:LOCALAPPDATA\flex\src\packages"
pip install -e "$src\flex-core[postgres,tdms]" -e "$src\flex-nextcloud" -e "$src\flex-asana"
```

## Using the configured instruments

| Where | How |
|---|---|
| A script or notebook | `flex.open_station()` |
| A run | The `station` argument of `run(station, **params)` |
| An experiment record | `exp.add_instrument(station.lockin)` |
| The shell | `flex instruments --probe` connects each one and reports |

In the LevyLab setup, `CESession` can take an experiment's instruments from
the Configure Experiments file instead. See
[CESession](experiments.md#cesession).
