# Migrating from v1

FLEX v1 remains on the `main` branch. v2 is a separate installation, and a
v1 script does not have to be rewritten to run on it: the v1 import paths,
constructors and method names are still accepted. This page explains what
keeps working, what does not, and how the v1 and v2 spellings correspond.

## Running a v1 script unchanged

```python
from flex.inst.levylab.Lockin import Lockin      # v1 import path
from flex.exp.experiment import Experiment

exp = Experiment("jane.doe", notes="first cooldown")
lockin = exp.init(Lockin)                        # v1 constructor: no name
lockin.setAO_Amplitude(1, 0.01)                  # v1 method name
exp.end()
```

On v2 this runs as written. `flex.inst.levylab.Lockin.Lockin` is the v2
lock-in driver with a thin wrapper:

- The constructor takes v1's arguments. `Lockin()` and `Lockin(address)`
  both work.
- A v1 method name resolves to the v2 method. The first use of each name
  prints a `DeprecationWarning` giving the v2 spelling.
- `_send_command(cmd, params)` returns `{"result": ...}` as in v1.
- `PPMS1`, `PPMS2`, `PPMS3` and `PPMSW1` are the one `PPMS` driver with the
  address each used in v1.

The commands sent to the instruments are the same in both versions.

## What behaves differently

These differences are not hidden by the compatibility layer.

**Instrument errors raise.** In v1 a JSON-RPC error returned `None`. In v2
it raises `ZMQInstrumentError`. A script that relied on a silent `None` will
now stop at that line.

**A timeout no longer breaks the connection.** v2 raises `TimeoutError`,
resets the socket, and the next call works.

**Records go to new tables.** v2 writes `flex_experiments`,
`flex_measurements` and related tables, in SQLite by default or PostgreSQL
when configured. It does not read or write v1's `exp` and `meas` tables.
Moving the historical records is a one-time job to plan with whoever
maintains the lab database.

**Any user name is accepted.** v1 checked the user against a generated list.
v2 records the string it is given. A lab that wants the check can add it as
an `on_experiment_start` hook.

**IDs have a suffix.** Experiment and measurement IDs are a timestamp plus
four random characters (`20260709153053-bee7`), so two starts in the same
second cannot collide.

## What was not carried over

| v1 | Status in v2 |
|---|---|
| `flex.lv` (running LabVIEW VIs through g-cli) | Not included |
| `flex.exp.pund` | Not included. It is an experiment, not framework code; write it as a script using `Scan` |
| `flex.db.FLEXDB` (raw SQL) | Replaced by the metadata store. `flex.db` now holds the store backends |
| `flex.tdms.flexTDMS.write_tdms` | Replaced by `[data] writer = "tdms"` |
| `flex.asana.Asana`, the n8n webhook | Replaced by the `flex-asana` package |
| `Krohn_Hite_7008.configureChannel` | Use `update_channel(channel, **changes)` |

The v1 file `src/flex/asana/Asana.py` contained an Asana access token in an
early commit. The token is still in the repository history and should be
revoked if it has not been already.

## v1 and v2 side by side

### Imports

| v1 | v2 |
|---|---|
| `from flex.inst.base import Instrument` | `from flex import ZMQInstrument` (also `VISAInstrument`, `TCPInstrument`, `SerialInstrument`) |
| `from flex.inst.levylab.Lockin import Lockin` | `from flex_drivers.levylab.lockin import Lockin` |
| `from flex.inst.levylab.TransportServer import Transport` | `from flex_drivers.levylab.transport_server import TransportServer` |
| `from flex.inst.levylab.Krohn_Hite_7008 import Krohn_Hite_7008` | `from flex_drivers.levylab.krohn_hite import KrohnHite7008` |
| `from flex.exp.experiment import Experiment` | `from flex import Experiment` |
| `from flex.exp.CESession import CESession` | `from flex import CESession` |

### Constructors and calls

| v1 | v2 |
|---|---|
| `Lockin(address)` | `Lockin(name, address)`, both optional |
| `PPMS2()` | `PPMS("ppms", "tcp://localhost:29172")`, or an entry in `flex.toml` |
| `inst._send_command(cmd, params)["result"]` | `inst.call(cmd, params)` |
| `lockin.setAO_Amplitude(1, 0.01)` | `lockin.set_ao_amplitude(1, 0.01)` |
| `lockin.setAO(configs)` | `lockin.set_ao_configs(configs)` |
| `lockin.set_ao(channel, **fields)` | `lockin.update_ao_config(channel, **fields)` |
| `exp.init(Lockin)` | `exp.add(Lockin)`, or `exp.add_instrument(station.lockin)` |
| `exp.new_measurement(notes="...")` | `exp.measurement("name")` |

v2 method names are the v1 names in snake_case. Three lock-in names changed
meaning and are listed above; the compatibility layer keeps their v1 meaning
under the v1 name.

### Setup

| v1 | v2 |
|---|---|
| Clone and `pip install -e .` | The installer, then copy `examples/levylab.toml` into place |
| Database, Nextcloud and n8n addresses in the code | `flex.toml` |
| Each script builds its own instruments | `flex.open_station()` |
| No limits | `@limits` on drivers, `[instruments.<name>.limits]` per station |

## Suggested order

1. Install v2 on one station and complete the
   [hardware checklist](hardware-checklist.md).
2. Run existing v1 scripts on it unchanged and fix what the warnings and the
   error behaviour turn up.
3. Describe the station in `flex.toml` and move scripts to
   `flex.open_station()`.
4. Add limits and safe states for the station.
5. Move long measurements to `flex run`.
