# Write a driver

A FLEX driver is one Python class. A protocol base supplies the connection;
the driver declares what the instrument offers, what is safe to send it, and
how to leave it safe. This tutorial writes a driver for a source-meter, the
`Acme4000`, from the generated template to a station entry.

Background: [Instruments & drivers](../concepts/instruments.md). For three
complete drivers in context (a LabVIEW app, a VISA stage, a serial amplifier),
see [Add instruments](add-instruments.md).

## 1. Generate the driver

Pick the base from how the instrument is connected:

| Connection | `--protocol` | Base class | Constructor takes |
|---|---|---|---|
| GPIB, USB-TMC, any VISA resource | `visa` (default) | `VISAInstrument` | `resource` |
| Raw TCP socket, line-based text | `tcp` | `TCPInstrument` | `host`, `port` |
| COM port | `serial` | `SerialInstrument` | `port` (and `baudrate=`) |
| JSON-RPC over ZMQ (LevyLab LabVIEW apps) | `zmq` | `ZMQInstrument` | `address` |

```
flex new driver Acme4000 --protocol visa
```

This writes two files in the current directory (`--out <dir>` to change it;
an existing file is never overwritten):

- `acme4000.py`, the driver;
- `test_acme4000.py`, its tests (`--no-tests` to skip).

Both work as generated. Run the tests before changing anything:

```
pytest test_acme4000.py
```

They pass, because the template includes a simulation of the driver. The
rest of this tutorial goes through what the template contains and what to
change.

## 2. Parameters and operations

The template's driver, with the example commands that you replace:

```python
VOLTAGE_MAX = 10.0


class Acme4000(VISAInstrument):
    def __init__(self, name: str = "acme4000", resource: str = "GPIB0::1::INSTR", **kwargs):
        super().__init__(name, resource, **kwargs)
        self._setup()

    def _setup(self) -> None:
        """Parameters: shared by the driver and its simulation."""
        self.voltage = self.add_parameter(
            "voltage", get_cmd="SOUR:VOLT?", set_cmd="SOUR:VOLT {}",
            get_parser=float, unit="V", vals=Numbers(-VOLTAGE_MAX, VOLTAGE_MAX),
            doc="Output voltage",
        )

    @limits(volts=(-VOLTAGE_MAX, VOLTAGE_MAX), step=(0.001, 1.0))
    def ramp(self, volts: float, step: float = 0.1) -> None:
        """Step the output to ``volts``, at most ``step`` volts at a time."""
        ...

    @read
    def measure_current(self) -> float:
        """The measured current (A)."""
        return float(self.query("MEAS:CURR?"))

    def safe(self) -> None:
        """Output to zero: what the station applies when a run fails or is aborted."""
        self.voltage(0.0)
```

**Parameters** are single quantities with a unit: `voltage` here. Use one for
anything that is swept, logged or plotted. `Scan`, background logging, data
files and the dashboard take the name and unit from it. `get_cmd` and
`set_cmd` are the commands; `get_parser` turns the reply into a number.

**Operations** are the driver's public methods: `ramp`, `measure_current`.
Use them for everything else: actions, settings with several arguments,
per-channel calls. Every operation needs a docstring. The station sends it to
clients, the dashboard shows it, and an AI agent reads nothing else.

Names starting with `_` are private: `_setup` is not an operation, and no
client can call it.

## 3. Say what is safe

Three declarations protect the instrument and the sample. They are checked
inside the driver, so they hold for a notebook, a run, the dashboard and an
AI agent alike.

| Declaration | What it does |
|---|---|
| `vals=Numbers(lo, hi)` or `Enum(...)` on a parameter | A value outside is refused before it is sent |
| `@limits(arg=(lo, hi))` on an operation | The same, for the named arguments |
| `@read` on an operation | It changes nothing, so it is allowed while a run holds the station. Unmarked operations are writes, except names starting with `get`, `read`, `is_`, `has_` |

Then the safe state. `safe()` should leave the instrument harmless when
nobody is watching: output off, motion stopped. The station calls it when a
run fails, is aborted, or dies, and when someone presses Make safe. Keep it
to what is right for this instrument in every setup. What depends on the
setup goes in the station's `flex.toml` (step 6).

## 4. The simulation

`simulated()` returns the driver without hardware. The template's
`SimulatedAcme4000` is the same class with its transport replaced by a
memory: `SOUR:VOLT 1.5` is remembered and returned by `SOUR:VOLT?`. It runs
the driver's own parameters, operations, limits and safe state, so a test on
it tests the real code.

The simulation is used by:

- `simulate = true` in `flex.toml`, to try a station without hardware;
- the tests;
- AI agents' runs, which are checked against it before they reach hardware.

Make it more realistic where it matters (a reading that follows the output,
a delay, noise) by changing `write` and `query` in the simulated class.

## 5. Test

The generated test file does three things, all on the simulation:

```python
def test_it_keeps_the_instrument_contract():
    check_driver_class(Acme4000)
```

`flex.testing.check_driver_class` runs the contract every instrument keeps:
every operation has a docstring, no operation is named like a parameter,
everything the driver reports can be sent as JSON, every parameter can be
read, and `make_safe()` works. A failure names what is wrong.

The other two tests check that `ramp` reaches its target and that limits
refuse a bad value. Add a test for each operation you write.

For a driver of a LabVIEW app, also test the exact wire traffic with
`FakeIFServer`, an in-process stand-in for the app:

```python
from flex.protocols.testing import FakeIFServer
from flex.testing import check_driver_class


def test_pressure():
    with FakeIFServer({"getPressure": 1.3e-6}) as server:
        with MyCryostat("cryo", server.address) as dev:
            assert dev.get_pressure() == 1.3e-6
        assert server.requests[-1]["method"] == "getPressure"
        check_driver_class(MyCryostat, "cryo", address=server.address)
```

A handler can be a function of the request's parameters, and can raise to
produce an error reply. `server.delay` makes replies slow, for timeouts.

For VISA, TCP and serial drivers, the simulation is usually enough. To check
the exact commands, the pattern in `packages/flex-drivers/tests/test_sr7270.py`
replaces the VISA resource with a small fake that records what is written.

## 6. Use it

Directly, in a script or notebook:

```python
from acme4000 import Acme4000

with Acme4000(resource="GPIB0::24::INSTR") as src:
    src.ramp(1.0)
    print(src.measure_current())
```

In a station, by a `"module:Class"` reference. Nothing needs registering:

```toml
[instruments.source]
driver  = "my_drivers.acme4000:Acme4000"
address = "GPIB0::24::INSTR"

[instruments.source.limits]
voltage = [-2, 2]              # tighter than the driver's, for this sample

[instruments.source.safe]
voltage = 0
```

`address` is passed after the instrument name; any other key goes to the
constructor as a keyword argument. The station's limits are added on top of
the driver's and can only tighten them. See [The station](../concepts/station.md).

To keep several drivers together, make a package:

```
flex new package flex-drivers-mylab
```

Move the driver in, install it with `pip install -e flex-drivers-mylab`, and
refer to it as `flex_drivers_mylab.acme4000:Acme4000`. To give it a short
name, either add a `flex.drivers` entry point to the package's
`pyproject.toml`, or contribute it to `flex-drivers` with a line in its
`CATALOG`.

## LabVIEW app drivers

A driver for a LevyLab Instrument-Framework app inherits `ZMQInstrument`
(`--protocol zmq`). Two conventions apply:

- **The app's spelling on the wire, Python's in the code.** `set_range` sends
  `setRange` with the key `Range`, exactly as the app expects.
- **`lv_class`** is the app's LabVIEW class name, so `CESession` can match
  the app to the driver:

```python
class MyCryostat(ZMQInstrument):
    lv_class = "Instrument.MyCryostat.lvclass"
```

If the app implements the standard temperature or magnet commands, mix in
`IFTemperatureCommands` or `IFMagnetCommands` from
`flex_drivers.levylab._commands` instead of writing them again.

## Checklist

- The base matches the connection; the constructor has sensible defaults.
- Quantities that are swept or logged are parameters, with units.
- Every operation has a docstring.
- Anything that reaches the sample has limits.
- Operations that change nothing are marked `@read` or named `get_...`.
- `safe()` leaves the instrument harmless.
- Operations return plain values: numbers, strings, lists, dicts, numpy arrays.
- `close()` releases the connection and may be called twice.
- Errors are raised, not printed: a printed message is lost in a background process.
- `simulated()` returns a working stand-in.
- `check_driver_class` passes, and each operation has a test.
