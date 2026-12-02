# Instruments & drivers

A FLEX driver is a Python class. It inherits its connection from a protocol
base class, defines the instrument's operations as methods, and may declare
scalar quantities as parameters. Nothing has to be registered before a
driver can be used.

```python
from flex import VISAInstrument, limits, read

class Source(VISAInstrument):
    def __init__(self, name="source", resource="GPIB0::24::INSTR", **kwargs):
        super().__init__(name, resource, **kwargs)
        self.voltage = self.add_parameter(
            "voltage", get_cmd="SOUR:VOLT?", set_cmd="SOUR:VOLT {}",
            get_parser=float, unit="V",
        )

    @limits(amps=(0, 0.1))
    def set_compliance(self, amps: float) -> None:
        """Set the current compliance."""
        self.write(f"SENS:CURR:PROT {amps}")

    @read
    def measure_current(self) -> float:
        return float(self.query("MEAS:CURR?"))
```

## The Instrument base class

`flex.instrument.Instrument` holds everything that does not depend on the
connection: the name, a logger (`inst.<name>`), the parameters, the list of
operations, limits, the safe state, `snapshot()` and `idn()`. An instrument
is a context manager; leaving the `with` block closes the connection.

## Protocol base classes

| Class | Connection | Transport methods |
|---|---|---|
| `VISAInstrument` | GPIB, USB, RS-232 and TCPIP INSTR through VISA | `query(cmd)`, `write(cmd)` |
| `TCPInstrument` | Raw TCP socket, line-based text | `query(cmd)`, `write(cmd)` |
| `SerialInstrument` | COM port | `query(cmd)`, `write(cmd)` |
| `ZMQInstrument` | JSON-RPC 2.0 over a ZMQ REQ socket | `call(method, params)` |

All four connect in `__init__` and raise if the connection cannot be opened.
A constructed driver is a connected driver. All take a `timeout` in seconds.

`ZMQInstrument` speaks the JSON-RPC dialect of the LevyLab Instrument
Framework and works with any JSON-RPC endpoint over ZMQ:

- On connect it sends `ACK` to verify the endpoint. Pass
  `connect_check=False` to skip this.
- An error reply raises `ZMQInstrumentError`, which carries `.code` and
  `.data`.
- A missed reply raises `TimeoutError` and resets the socket. A REQ socket
  that has missed a reply cannot be used again, so without the reset every
  later call would fail.

## Operations

Every public method a driver defines is an *operation*. Operations are what
a station offers to its clients, and `instrument.methods()` lists them with
their signature, docstring, limits, and whether they read or write.

The transport methods of the protocol classes (`call`, `query`, `write`,
`read`) are not operations. They are available to the driver and to code
that holds the instrument object directly, but a station does not expose
them.

### Reads and writes

A station needs to know whether an operation changes the instrument, because
during a run only the run may change it.

- `@read` marks an operation that leaves the instrument unchanged.
- `@write` marks one that changes it.
- An unmarked operation is a read if its name starts with `get`, `read`,
  `is_`, `has_`, `idn` or `help`. Otherwise it is a write.

The naming convention covers most drivers. Use the decorators where a name
would mislead: `measure()` reads, and a `get_and_clear_errors()` writes.

### Limits

`@limits` restricts the values of named arguments:

```python
@limits(volts=(-10, 10), mode=("CV", "CC"))
def output(self, volts: float, mode: str = "CV") -> None: ...
```

| Written as | Means |
|---|---|
| `(low, high)` | A number between the two, inclusive. `None` leaves a side open. |
| any other sequence | One of the listed values |
| `Numbers(low, high)`, `Enum(...)` | The same, explicitly |

The check runs before the method body, so a value outside its limits raises
`ValueError` and nothing reaches the instrument. Defaults are checked too.

A station can add limits in `flex.toml` without touching the driver. See
[The station](station.md#limits).

## Parameters

A parameter is a named quantity with a unit that can be read, written, or
both.

```python
self.add_parameter(name, *, get_cmd=None, set_cmd=None, getter=None,
                   setter=None, get_parser=None, unit="", vals=None, doc="")
```

- `get_cmd` and `set_cmd` are command strings sent through the instrument's
  `query` and `write`. `set_cmd` is formatted with the value
  (`"SOUR:VOLT {}"`), and `get_parser` converts the reply.
- `getter` and `setter` are callables, for drivers whose methods already
  exist. Use one style or the other for each direction.
- `vals` limits the values that can be set: `Numbers(min, max)` or
  `Enum(*values)`.

Calling a parameter with no argument reads it, and with one argument sets it:

```python
source.voltage(0.5)
source.voltage()        # 0.5
```

Use a parameter when a quantity is a single value that will be swept, logged
or plotted. `Scan` takes parameters directly and uses their name and unit
for the data file's columns. Background logging (`log = [...]` in
`flex.toml`) also works on parameters. Use a method for everything else:
operations with several arguments, per-channel settings, actions.

A method can still be swept or recorded by passing it as a callable:

```python
Scan(sweep(lambda v: lockin.set_ao_dc(1, v), values, name="gate", unit="V")) \
    .measure(x=lambda: lockin.get_lockin_results(1, ("X",))["X"])
```

## Safe state

`safe()` puts the instrument in a state that can be left unattended. The
base implementation does nothing. Override it when there is an action that
is right for that instrument in every setup, such as stopping a stage:

```python
def safe(self) -> None:
    self.stop()
```

What is safe usually depends on what the instrument is connected to, so
most safe states are written per station in `flex.toml`. See
[The station](station.md#safe-state).

## Composite instruments and simulation

A driver can be built from other instruments instead of a connection, and
can offer a simulation of itself for `simulate = true`. Both are described in
[Apps and composite instruments](apps.md).

## The driver catalog

Drivers are grouped by vendor in `flex_drivers` (`aseq`, `colby`, `levylab`,
`newport`, `ophir`, `rotrics`, `sphere`, `srs`). The package exports one
dictionary that maps a short name to a class reference:

```python
CATALOG = {
    "srs.sr7270": "flex_drivers.srs.sr7270:SR7270",
    "levylab.lockin": "flex_drivers.levylab.lockin:Lockin",
    ...
}
```

Importing `flex_drivers` imports no driver module. A driver is loaded when
it is first used.

There are two ways to get a driver class:

- Import it: `from flex_drivers.srs.sr7270 import SR7270`.
- Name it in `flex.toml`: `driver = "srs.sr7270"`. `flex drivers` lists the
  available names. A driver from your own package is named by reference,
  `driver = "my_drivers.acme:Acme4000"`, or given a short name with a
  `flex.drivers` entry point in that package's `pyproject.toml`.

The Newport and Ophir drivers need `flex-drivers[windows]` and the vendor's
runtime. Both are loaded when the driver is constructed, not on import.

## LevyLab drivers

Drivers for LevyLab Instrument-Framework applications carry the LabVIEW
class name the application reports:

```python
class Lockin(ZMQInstrument):
    lv_class = "Instrument.Lockin.lvclass"
```

`flex_drivers.levylab.lvclass_registry()` builds a lookup from these names.
`CESession` uses it to connect the right driver to each instrument listed in
the Configure Experiments file. See the [LevyLab guide](../levylab.md).

Method names are snake_case. The command sent to the application keeps its
original spelling: `set_ao_amplitude` sends `setAO_Amplitude`.

## Testing without hardware

`flex.protocols.testing.FakeIFServer` is an in-process server that speaks the
Instrument-Framework protocol and records every request:

```python
with FakeIFServer({"getTemperature": 300.0}) as app:
    ppms = PPMS("ppms", app.address)
    assert ppms.get_temperature() == 300.0
    assert app.requests[-1]["method"] == "getTemperature"
```

`flex.SimulatedInstrument` is a text-protocol instrument with canned replies
and in-memory parameters (`add_sim_parameter`). It is used in the
[Quickstart](../quickstart.md) and throughout the test suite. See
[Write a driver](../tutorials/write-a-driver.md) for a full example.
