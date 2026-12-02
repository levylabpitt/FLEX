# Write an app

An app is a setup with its own program: a composite instrument, its
simulation, a window, and a guide for AI agents. The pulse shaper is one.
This tutorial creates a new app from the template and turns it into a real
one. Background: [Apps and composite instruments](../concepts/apps.md).

## 1. Generate it

From the repository root:

```
flex new app "Bench Light"
```

This writes `apps/flex-bench-light/` (`--out` to put it elsewhere; an
existing folder is never overwritten). The name may be written as
`bench-light`, `flex-bench-light` or `Bench Light`; all give the same app:

| | Name |
|---|---|
| Folder and package | `flex-bench-light` |
| Python module | `flex_bench_light` |
| Instrument class | `BenchLight` |
| Name in `flex.toml` | `bench_light` |
| Title in menus | Bench light |

Install it and try it on its simulation:

```
pip install -e apps/flex-bench-light
flex-bench-light --sim
pytest apps/flex-bench-light
```

The window shows a live reading and an output control. The tests run the
instrument, a station built from it, and the window in both modes.

## 2. What was generated

```
apps/flex-bench-light/
  pyproject.toml          dependencies and the two entry points
  README.md
  src/flex_bench_light/
    __init__.py           APP: title, description, module, guide
    __main__.py           python -m flex_bench_light
    instrument.py         BenchLight, the composite instrument
    sim.py                the simulated hardware
    gui.py                the window, and connect_hardware()
    guide.md              how AI agents should use the instrument
  tests/test_bench_light.py
```

The entry points in `pyproject.toml` are what make FLEX find the app once it
is installed: `driver = "bench_light"` works in `flex.toml`, the app appears
in `flex apps` and in the FLEX tray menu, and `flex shortcuts --app
bench-light` makes a desktop shortcut.

## 3. The instrument

`BenchLight` is built from one part, `device`, the hardware. It has a
parameter (`output`), a read operation (`measure`), a write operation with
limits (`set_output`), a safe state, and a simulation. Replace them with what
your setup does, keeping three rules:

- **Operations take and return plain data:** numbers, lists, dicts. Then
  they work the same on the object and through a station.
- **Operations are short.** Anything that takes many steps (a calibration, a
  scan) is a procedure: a function that calls the instrument's operations,
  run in the window or in a run script.
- **Parts come in through `use()`.** In a station they are the station's own
  instruments, named in `flex.toml`. When the app opens the hardware itself,
  it passes it in with `attach()`, which is marked `@local`: it is for code
  holding the object, and a station never offers it.

If the setup has several parts, name them all in `uses`:

```python
uses = {"slm": SLM, "spectrometer": Spectrometer}
```

The types may be classes or `Protocol`s listing the methods the instrument
needs, which lets the simulation's parts stand in for the real ones.

## 4. The simulation

`sim.py` holds a stand-in for the hardware, and `simulated()` builds the
instrument with it. Make it behave like the setup where that matters: if one
part's output feeds another's input (an SLM in front of a spectrometer),
give them one shared model, as the pulse shaper's simulation does. The tests,
`--sim`, `simulate = true` and AI agents' checks all run on it.

## 5. The window

`gui.py` is a small window that is given an instrument object and only calls
its operations. That one rule is what lets it run in both modes without
knowing which:

- **On its own:** the object is the instrument itself, with the hardware
  from `connect_hardware()`, or the simulation with `--sim`.
- **Through FLEX:** when FLEX runs this instrument, `open_instrument` returns
  the station's instead, and the window shows a FLEX badge. While a run holds
  the station, changes from the window are refused and the reason is shown.

Write `connect_hardware()` to open your device. Grow the window as the app
needs, keeping to the instrument's operations. Calls that take more than a
moment belong in a worker thread.

## 6. The guide

`guide.md` is handed to AI agents by FLEX's MCP server. Write it for a
capable reader who has never seen the setup: what the instrument does
physically, what to check before acting, how common requests map to
operations, what to ask when a request is ambiguous, and how to check the
result. The pulse shaper's guide is a complete example.

## 7. In a station

```toml
[instruments.device]
driver = "..."                    # the hardware's own driver

[instruments.bench_light]
driver = "bench_light"
uses = { device = "device" }
```

The composite owns its parts: anyone can read them, only the composite can
change them, and it is made safe before them. With no hardware:

```toml
[instruments.bench_light]
driver = "bench_light"
simulate = true
```

## Checklist

- Every operation has a docstring and returns plain data.
- Long procedures are functions over operations, not operations.
- The simulation behaves like the setup where it matters.
- The window only calls operations.
- `connect_hardware()` opens the real device.
- `guide.md` describes the instrument for an agent.
- The tests pass: `pytest apps/flex-bench-light`.
