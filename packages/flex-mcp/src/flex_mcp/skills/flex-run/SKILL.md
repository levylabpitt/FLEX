---
name: flex-run
description: Write and submit a FLEX run script that carries out a laboratory measurement on real instruments. Use when the user describes a measurement to perform on a FLEX station (a sweep, a cooldown, a time trace), asks to read or control lab instruments through FLEX, or asks for a FLEX experiment script.
---

# Writing a FLEX run

A run is a Python script that FLEX executes on the lab PC that owns the
instruments. It is the only way to change an instrument. A person reads the
script and approves it before it starts, so write it for that reader: short,
plain, and obvious about what it will do to the hardware.

## Before writing

1. Look at the station (`station` tool, or `flex.open_station().describe(methods=True)`).
   Use only the instruments, parameters and operations it lists, with the
   names and argument names it gives. Do not guess from the instrument's
   model what its driver offers.
2. Note the limits. A value outside a limit raises an error at that line and
   ends the run. Plan the measurement inside them. If the user asks for
   something outside a limit, say so and stop; the limit is the lab's
   decision.
3. Read current values first if the measurement depends on where things are
   (temperature, field, output state). Reading is always allowed.
4. If the request leaves out something that matters for the sample, such as
   the largest voltage, the ramp rate or the excitation amplitude, ask. Do
   not choose a value that goes onto the sample by yourself.

## The shape of a script

```python
import time

from flex import Experiment


def run(station, start=0.0, stop=1.0, points=21, dwell=0.2):
    source = station.source
    volts, amps = [], []
    with Experiment(name="IV curve") as exp:
        exp.add_instrument(source)
        source.output("on")
        try:
            with exp.measurement("IV") as m:
                for i in range(points):
                    v = start + (stop - start) * i / (points - 1)
                    source.voltage(v)
                    time.sleep(dwell)
                    a = source.current()
                    m.add_row(voltage=v, current=a)
                    volts.append(v)
                    amps.append(a)
                    print(f"{v:.3f} V  {a:.4e} A", flush=True)
        finally:
            source.voltage(0)
            source.output("off")
    return {"voltage": volts, "current": amps}
```

The rules this follows:

- **One function, `run(station, **params)`.** Everything adjustable is a
  keyword argument with a default, so the person approving sees the numbers
  and a later run can change them without a new script.
- **`station.<instrument>`** gives an instrument. A parameter is read by
  calling it with no argument and set by calling it with a value:
  `source.voltage()`, `source.voltage(0.5)`. An operation is an ordinary
  method call: `lockin.set_ao_amplitude(1, 0.01)`.
- **Record data in a measurement.** `Experiment` and `exp.measurement(...)`
  write the data file and the record of who measured what. `m.add_row(...)`
  takes one row; the column names are fixed by the first row. Use
  `m.add_array(name, array)` for a trace or an image.
- **Put the instruments back in `finally`.** It runs when the script ends,
  fails or is aborted. Return outputs to zero or off there. The station
  applies its own safe state after a failed or aborted run as well, but that
  is a backstop, not the plan.
- **Print progress with `flush=True`.** The log is how the user follows the
  run. One line per point is right; one per sample of a fast loop is not.
- **Return the results** as a dictionary of lists of numbers. The dashboard
  plots each list, and you get it back to report on. Keep it small:
  thousands of points, not millions. The full data is in the file.

`Scan` does the same loop with less code and handles interruption for you:

```python
import numpy as np

from flex import Experiment, Scan, sweep


def run(station, stop=1.0, points=21):
    source = station.source
    with Experiment(name="IV curve") as exp:
        exp.add_instrument(source)
        source.output("on")
        try:
            Scan(sweep(source.voltage, np.linspace(0, stop, points), delay=0.2)) \
                .measure(source.current) \
                .on_abort(lambda: source.voltage(0)) \
                .run(exp, name="IV", progress=False)
        finally:
            source.voltage(0)
            source.output("off")
```

Pass `progress=False`: a progress bar does not suit a log file. A target or
a measured quantity that is a method rather than a parameter is given as a
function: `sweep(lambda v: lockin.set_ao_dc(1, v), values, name="gate", unit="V")`
and `.measure(x=lambda: lockin.get_lockin_results(1, ("X",))["X"])`.

## Waiting for an instrument

Many operations start something slow and return at once: a temperature ramp,
a field sweep, a stage move. Poll for completion with a timeout:

```python
ppms.set_temperature(target, rate)
deadline = time.monotonic() + 3600
while abs(ppms.get_temperature() - target) > 0.05:
    if time.monotonic() > deadline:
        raise TimeoutError(f"{target} K not reached within an hour")
    time.sleep(5)
```

Never wait without a timeout. If the driver offers a call that blocks for
minutes until the instrument is done, prefer the starting call and a polling
loop: while one call to an instrument is in flight, nothing else reaches
that instrument, including your own cleanup after an abort.

## Do not

- Do not go around the station: no `pyvisa`, `serial` or sockets, and no
  driver classes constructed in the script. Use `station`.
- Do not write an endless loop. Every loop has a bound or a timeout.
- Do not catch an error and carry on as if the point was measured. Let it
  end the run; a failed run is safe and visible.
- Do not read or write files outside what `Experiment` records, install
  packages, or start other programs.
- Do not ramp hard to save time. Step and settle as the instrument and the
  sample need.

## Submitting and following a run

With the MCP tools: `submit_run(script, params, name)`, then tell the user
it is waiting for their approval in the FLEX dashboard and say in a sentence
what it will do and the largest values it will apply. Then `wait_for_run`.
From a terminal: `flex run script.py -p stop=2` starts it directly.

When it has ended, report the status, the result, and the experiment ID so
the user can find the data. If it failed, quote the error line from the log
and say what you would change. Do not resubmit a failed run unchanged.
