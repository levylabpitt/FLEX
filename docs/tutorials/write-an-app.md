# Write an app

An app is a desktop program that opens its hardware and serves it to FLEX. This
tutorial creates one from the template. Background:
[Apps and composite instruments](../concepts/apps.md).

## 1. Generate it

From the repository root:

```
flex new app "Bench Light"
```

This writes `apps/flex-bench-light/` (`--out` to put it elsewhere; an existing
folder is never overwritten):

```
apps/flex-bench-light/
  pyproject.toml
  README.md
  src/flex_bench_light/
    __init__.py           the port, and how FLEX lists the app
    __main__.py           python -m flex_bench_light
    instrument.py         BenchLight, the instrument
    sim.py                the simulated hardware
    gui.py                the window, and connect_hardware()
    guide.md              how AI agents should use the instrument
  tests/test_bench_light.py
```

Install it and try it on its simulation:

```
pip install -e apps/flex-bench-light
flex-bench-light --sim
pytest apps/flex-bench-light
```

## 2. Make it yours

- **`PORT`** in `__init__.py`: one that no other app uses. Events go to the next one.
- **`instrument.py`**: a parameter (`output`), a read operation (`measure`), a
  write operation with limits (`set_output`) and a safe state. Replace them with
  what your setup does. Operations take and return plain data, and are short;
  anything with many steps is a function that calls them.
- **`connect_hardware()`** in `gui.py`: open your device and return it.
- **`sim.py`**: make it behave like the setup where that matters. The tests,
  `--sim` and AI agents' checks run on it.
- **`gui.py`**: the window only calls the instrument's operations, through the
  app's own server. While a FLEX run holds the instrument, changes are refused
  and the reason is shown. Put calls longer than a moment in a worker thread.
- **`guide.md`**: write it for a capable reader who has never seen the setup:
  what the instrument does physically, what to check before acting, which
  operations answer common requests, and how to check the result. The pulse
  shaper's guide is a complete example.

## 3. In a station

With the app running:

```toml
[instruments.bench_light]
driver = "flex.remote"
address = "tcp://localhost:29540"
```
