# Add instruments: a LabVIEW app, VISA and serial

[Write a driver](write-a-driver.md) explains the parts of one driver. This
page adds three instruments to a station end to end, the three kinds met in
the lab:

- a Hall probe with its own **LabVIEW app** (Instrument Framework, over ZMQ);
- a motorized stage on **VISA**;
- an amplifier on a **serial** port.

## Why drivers look the way they do

A driver is the only code that knows an instrument's language. Everything
else is generic: it asks the driver what it offers and works with that.

```
 script · notebook · dashboard · AI agent       knows no instrument
        │  "call stage.move_to(5)"
        ▼
 station server  (flex serve)                   access, queues, limits, lease
        │
        ▼
 YOUR DRIVER                                     the only instrument-specific code
   parameters + operations + limits + safe()     "move_to(5)" -> "MOVE 5.0"
        │
        ▼
 protocol base class                             the connection
   ZMQInstrument · VISAInstrument · SerialInstrument
        │
        ▼
 the instrument  (LabVIEW app / GPIB / COM port)
```

Two consequences:

- **Write the driver once.** Every client reaches the instrument through the
  station. A fix lands in one place.
- **The driver describes itself.** Its parameters are what the dashboard
  shows; its operations, with their docstrings and limits, are what scripts
  and agents can call. There is no separate interface file.

Each driver below starts from the template:

```
flex new driver HallProbe --protocol zmq
flex new driver Stage --protocol visa
flex new driver Amplifier --protocol serial
```

## 1. A LabVIEW app: the Hall probe

The app already exists and answers JSON-RPC verbs. The driver keeps the
app's verbs and keys on the wire and gives them Python names.

```python
from flex.instrument import Enum, limits
from flex.protocols import ZMQInstrument


class HallProbe(ZMQInstrument):
    lv_class = "Instrument.HallProbe.lvclass"

    def __init__(self, name="hall", address="tcp://localhost:29300", **kwargs):
        super().__init__(name, address, **kwargs)
        self.add_parameter("field", getter=self.get_field, unit="T", doc="Measured field")

    def get_field(self) -> float:
        """The measured field (T)."""
        reply = self.call("getField")
        return reply["field"] if isinstance(reply, dict) else reply

    @limits(tesla=Enum(0.1, 1.0, 10.0))
    def set_range(self, tesla: float) -> None:
        """Set the measurement range (T): 0.1, 1 or 10."""
        self.call("setRange", {"Range": tesla})
```

- **Exact verbs and keys on the wire.** The app is the reference. A mismatch
  is a bug in the driver.
- **Unwrap replies in the driver.** Apps answer in different shapes: a bare
  number, a dict, `null` for setters. Callers should get a number.
- **`lv_class`** lets `CESession` recognise the app on a lab PC.

To find an app's verbs, connect and call `help()`. Look at real replies with
a read-only probe (`examples/experiments/probe.py`) before writing the
unwrapping. Test against `FakeIFServer` with the verbs the app answers.

## 2. VISA: the motorized stage

```python
import time

from flex.instrument import Numbers, read
from flex.protocols import VISAInstrument


class Stage(VISAInstrument):
    def __init__(self, name="stage", resource="GPIB0::7::INSTR", **kwargs):
        super().__init__(name, resource, read_termination="\r\n", **kwargs)
        self.add_parameter("position", get_cmd="POS?", set_cmd="MOVE {}", get_parser=float,
                           unit="mm", vals=Numbers(0, 50), doc="Stage position")

    @read
    def moving(self) -> bool:
        """Whether the stage is moving."""
        return self.query("MOT?") == "1"

    def wait_until_stopped(self, timeout: float = 60.0, poll: float = 0.1) -> None:
        """Wait for the motion to end; raises after ``timeout`` seconds."""
        began = time.monotonic()
        while self.moving():
            if time.monotonic() - began > timeout:
                raise TimeoutError(f"stage still moving after {timeout:.0f} s")
            time.sleep(poll)

    def stop(self) -> None:
        """Stop any motion."""
        self.write("STOP")

    def safe(self) -> None:
        """Stop: a stage left moving can crash."""
        self.stop()
```

- **`vals=Numbers(0, 50)`** refuses a position past the end of travel before
  it is sent.
- **`moving()` is marked `@read`.** Its name does not say so, and a run's
  status checks would otherwise be refused while someone else holds the
  station.
- **Waiting has a timeout.** A move that never finishes fails instead of
  hanging a run.
- **Keep operations short.** The station runs one command at a time per
  instrument. A method that blocks for minutes also blocks the `stop()` an
  abort needs. Start long motions and poll from the script.
- **`safe()` stops the stage.** That is right for this stage in any setup.

## 3. Serial: the amplifier

```python
from flex.instrument import Enum
from flex.protocols import SerialInstrument


class Amplifier(SerialInstrument):
    def __init__(self, name="amp", port="COM4", baudrate=19200, **kwargs):
        super().__init__(name, port, baudrate=baudrate, terminator=b"\r", **kwargs)
        self.add_parameter("gain", get_cmd="GAIN?", set_cmd="GAIN {}", get_parser=int,
                           vals=Enum(1, 10, 100, 1000), doc="Gain")
        self.add_parameter("coupling", get_cmd="CPL?", set_cmd="CPL {}",
                           vals=Enum("AC", "DC"), doc="Input coupling")

    def idn(self) -> dict[str, str | None]:
        """Identification: this amplifier does not understand *IDN?."""
        return {"vendor": "Acme", "model": self.query("ID?"), "serial": None, "firmware": None}
```

- **Serial settings that belong to the instrument live in the driver.** The
  terminator is fixed by the amplifier. The baud rate can differ per unit, so
  it is an argument `flex.toml` can set.
- **`Enum` lists the legal values.** Anything else is refused.
- **Override `idn()` for instruments that are not SCPI.**

## Wire them into the station

Put the drivers in a package (`flex new package flex-drivers-mylab`) and list
them in the PC's `flex.toml`, with limits and safe states for this setup:

```toml
[instruments.hall]
driver  = "flex_drivers_mylab.hall:HallProbe"
address = "tcp://localhost:29300"

[instruments.stage]
driver  = "flex_drivers_mylab.stage:Stage"
address = "GPIB0::7::INSTR"

[instruments.stage.limits]
position = [5, 45]          # the sample holder is in the way at the ends

[instruments.amp]
driver   = "flex_drivers_mylab.amp:Amplifier"
address  = "COM4"
baudrate = 9600

[instruments.amp.safe]
gain = 1
```

Start FLEX and the three drivers become one station:

```
 script · notebook · dashboard · AI agent       clients, on any PC
          │
          ▼
 ┌─ flex serve ──────────────────────────────────────────────┐
 │  one worker per instrument                                  │
 │  hall: HallProbe      stage: Stage        amp: Amplifier    │
 └───────┬──────────────────────┬────────────────────┬────────┘
         │ ZMQ                  │ VISA               │ COM4
         ▼                      ▼                    ▼
   LabVIEW Hall app        motorized stage        amplifier
```

With no further code:

```python
station = flex.open_station()
station.hall.field()               # a read
station.stage.position(12.5)       # a write, within the station's limits
station.stage.wait_until_stopped()
station.amp.gain(100)
```

The dashboard shows all three with live values and their limits. A run holds
the station while it runs, and a failed run leaves the stage stopped and the
amplifier at gain 1.

Try the station before the hardware is connected by adding `simulate = true`
to each entry: every driver from the template has a simulation.

## What keeps a driver compatible with all this

- **Public methods are operations.** Give each a docstring. Names starting
  with `_` stay private.
- **Return plain values.** Numbers, strings, lists, dicts and numpy arrays
  cross the wire as JSON.
- **Connect in `__init__`, release in `close()`.** `close()` may be called
  twice.
- **Raise, don't print.** An exception becomes an error the caller sees. A
  printed message is lost in a background process.
- **Run `check_driver_class` in the driver's tests.** It checks all of the
  above. See [Write a driver](write-a-driver.md#5-test).
