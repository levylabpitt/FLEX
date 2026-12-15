# LevyLab Guide

The LevyLab setup connects FLEX to the lab's LabVIEW **Instrument
Framework** (IF): each instrument runs as an IF app exposing a JSON-RPC API
over ZMQ, experiments are configured in the **Configure Experiments VI**, data
goes to TDMS + Nextcloud, metadata to the lab PostgreSQL, and Asana gets a
task per experiment via `flex-asana` — the Asana API directly, no n8n.

## Setup (once per machine)

```powershell
irm https://raw.githubusercontent.com/levylabpitt/FLEX/v2/install.ps1 | iex
$src = "$env:LOCALAPPDATA\flex\src\packages"   # the installer's checkout
pip install -e "$src\flex-core[postgres,tdms]" -e "$src\flex-nextcloud" -e "$src\flex-asana"
Copy-Item examples\levylab.toml "$env:LOCALAPPDATA\flex\config.toml"
$env:NEXTCLOUD_PASSWORD = '...'              # or add to the machine environment
$env:ASANA_ACCESS_TOKEN = '...'
$env:ASANA_EXPERIMENTS_PROJECT_GID = '...'
```

(`examples/levylab.toml` in the repo is the lab's shared configuration —
PostgreSQL, TDMS, Nextcloud, Asana. Copy it, then add your bench's
`[instruments.*]` entries locally if you don't use `CESession`.)

## CESession

`CESession` is an `Experiment` bootstrapped from the Configure Experiments VI:
it reads `Control Experiment.json`, connects a driver to every configured IF
app (matched by LabVIEW class), and attaches them by their CE type. It is an
alternative to `[instruments.*]` + `exp.load_instruments()`, not a
replacement: both fill `exp.instruments`.

```python
from flex import CESession, Scan, sweep
import numpy as np

with CESession() as exp:                       # user/device/wiring from the VI
    exp.DAQ.set_ao_dc(1, 0.0)
    print(exp.wiring)                          # {lockin ch: (electrode, label)}

    def gate(v):
        exp.DAQ.set_ao_dc(1, v)

    Scan(sweep(gate, np.linspace(0, 1, 101), delay=0.1, unit="V")) \
        .measure(x=lambda: exp.DAQ.get_lockin_result(1, "X")) \
        .on_abort(lambda: exp.DAQ.set_ao_dc(1, 0.0)) \
        .run(exp, name="gate sweep")
```

Everything from the base `Experiment` applies: measurements write TDMS files
(per the levylab config), records land in PostgreSQL, `exp.update()` picks up
instruments added in the VI while running, and an Asana task tracks the run
from start to end (see [Experiments & data](concepts/experiments.md#notifications)).

## Talking to IF apps directly

Every IF driver is a `ZMQInstrument`; drivers are thin, and raw access is
always available:

```python
from flex_drivers.levylab.lockin import Lockin

with Lockin("lockin", "tcp://localhost:29170") as li:
    li.set_ao_amplitude(1, 0.1)         # sends setAO_Amplitude
    print(li.get_results())
    print(li.help())                    # the IF app's own method list
    li.call("setSweep", {...})          # any method, verbatim
```

Errors from the IF (`error` in the JSON-RPC reply) raise
`ZMQInstrumentError`; a dead app raises `TimeoutError` and the connection
recovers on the next call.

## Multichannel Lock-in 3.11

- **Output rate:** `set_fs_out(rate)` and `get_fs_out()` (0 is automatic).
  The lock-in applies Fs divided by a whole number, so `set_fs_out` returns
  the rate it applied. `Fs_Out` is no longer part of `set_sampling`.
- **Time constant:** before 3.11 the filter used twice the TC that was set.
  At the same setting, 3.11 settles twice as fast with about 1.4× the noise
  on X and Y; double the TC for the old filtering. The driver saves the
  lock-in's `IDN` (with its version) in its metadata, which goes into each
  experiment's snapshot, so you can tell which data was taken before 3.11.
- **Live stream:** subscribe instead of polling. It connects straight to
  the lock-in's PC on port 29169, so use it in a run script or an app, not
  through the station:

```python
with lockin.stream("waveforms.ai") as live:
    message = live.receive()             # or: for message in live: ...
    t, x = message.times(), message.channel(1)   # Unix times, float64 samples
    # message.missed > 0 means messages were dropped (a gap in seq)

with lockin.stream("sweep") as live:     # sweep data arrives when a sweep ends
    lockin.set_state("start sweep")
    x = live.wait_for("sweep.x", timeout=120)
```

Topics: `state`, `results`, `waveforms.ai`, `waveforms.ao`, `sweep.ai`,
`sweep.ao`, `sweep.x`, `sweep.y` (`waveforms` and `sweep` are the groups).
Only one lock-in per PC can stream, since the port is fixed.

**Watching it live.** A window with the latest AI buffer and either each
channel's mean over time or, with `--iv`, an I-V curve drawn as the sweep runs
(each AI sample against the AO value at its time, from the buffers' timestamps):

```powershell
python -m flex_drivers.levylab.lockin_live --iv 1 1
```

`--host` for a lock-in on another PC, `--points` for I-V points per buffer.
It only reads.

**In a run script** (and so for ELVIS), the stream is opened from the
station's lock-in, and `BlockPairer` matches AI and AO buffers:

```python
from flex_drivers.levylab.lockin_stream import BlockPairer, open_stream

with open_stream(station.lockin, "waveforms", "sweep") as live:
    pairs = BlockPairer()
    ...
    if (block := pairs.add(live.receive(timeout=5))) is not None:
        volts, signal = block.iv(ai=1, ao=1, points=20)
```

The full example is in the `flex-run` guide that ELVIS reads.

## Non-IF instruments

Nothing requires the Instrument Framework: a plain VISA/serial instrument
(e.g. `flex_drivers.srs.SR7270`) registers into the same session next to IF
drivers:

```python
from flex_drivers.srs import SR7270

with CESession() as exp:
    exp.add(SR7270, "lockin2", serial="12345")
```

## Testing drivers without LabVIEW

`flex.protocols.testing.FakeIFServer` is an in-process fake IF app:

```python
from flex.protocols.testing import FakeIFServer

with FakeIFServer({"getResults": {"X": [1.0]}}) as server:
    li = Lockin("li", server.address)
    assert li.get_results() == {"X": [1.0]}
```

## The historical database

v2 writes to its own `flex_`-prefixed PostgreSQL tables (`flex_experiments`,
`flex_measurements`, `flex_notes`, ...). The v1 tables (`exp`, `meas`, `cell_log`) are untouched; migrating
them is a planned one-off — see the [migration notes](migration-v1-to-v2.md).
