# Apps and composite instruments

Some setups are more than one instrument. A pulse shaper is an SLM and a
spectrometer used together, with a calibration that ties them; a scanning
microscope is a DAQ and a stage. Such a setup usually has its own desktop
program as well. FLEX handles this with two ideas: the **composite instrument**,
which makes the setup one instrument of the station, and the **app**, which
packages it with its program.

## Composite instruments

A composite is a driver whose parts are other instruments of the same
station instead of a connection:

```toml
[instruments.slm]
driver = "jenoptik.slm_s640d"

[instruments.spectrometer]
driver = "aseq.spectrometer"

[instruments.shaper]
driver = "pulse_shaper"
uses = { slm = "slm", spectrometer = "spectrometer" }
```

The class declares the parts it needs, receives them as keyword arguments,
and registers them:

```python
class PulseShaper(Instrument):
    uses = {"slm": SLM, "spectrometer": Spectrometer}

    def __init__(self, name="shaper", *, slm, spectrometer):
        super().__init__(name)
        self.use(slm=slm, spectrometer=spectrometer)
```

The types in `uses` can be classes or `typing.Protocol` classes marked
`@runtime_checkable`. A protocol names the methods a part must have rather
than a model, so the composite works with any instrument that has them,
including a simulator.

The station treats a composite and its parts as one unit:

| Rule | Why |
|---|---|
| Parts are built first and passed in. A composite whose part failed to load fails too, with the part's error. | Nothing half-built runs |
| A part belongs to one composite. | Two owners would contradict each other |
| Anyone can read a part. Only the composite may change it. | A composite's measurement assumes nobody moved its parts in between |
| A composite and its parts share one worker in the station server. | Its multi-step operations are never interleaved with other commands to them |
| The safe state runs on the composite first, then on its parts. | The composite knows how to stop its parts together |
| Instruments close composites first. | Parts are still open while the composite shuts down |

`describe` reports `uses` and `part_of` for every instrument. The dashboard
shows each part under its composite, with its values but without setters.

## Simulation

Every driver can be replaced with a simulation by `simulate = true`:

```toml
[instruments.shaper]
driver = "pulse_shaper"
simulate = true
```

The station builds the driver's own simulation, `Driver.simulated(name, **options)`,
when it has one, and a generic stand-in otherwise. A composite's simulation
builds its parts itself, so `uses` is not needed when simulating: the pulse
shaper's simulated SLM and spectrometer share one model of the optics, so
that changing the SLM changes the spectrum the way it would on the bench.

An app should always provide a simulation. It is what its tests run on, what
a new user tries first, and what an AI agent's run is checked against before
it reaches the hardware.

## Apps

An app is a package in the repository's `apps/` folder that brings together a
composite instrument, its desktop program, and its procedures. There are two:
`apps/flex-pulse-shaper`, built on a composite instrument (an SLM and a
spectrometer), and `apps/flex-dscan`, built on a single driver (Sphere's
d-scan, `flex_drivers.sphere.dscan`) with procedures that combine it with any
other instrument, such as reading a lock-in against the wedge insertion.

### Layout

```
apps/flex-pulse-shaper/
  pyproject.toml
  README.md
  src/flex_pulse_shaper/
    __init__.py        APP: how FLEX lists and starts the program
    __main__.py        python -m flex_pulse_shaper starts the program
    instrument.py      the composite instrument: its operations and its state
    hardware.py        what the instrument does with its parts (private to it)
    rig.py             the program's view of the instrument: arrays, local binning
    station.py         finding the station's instrument
    sim.py             the simulation
    routines/          calibration and shaping procedures
    gui/               the desktop program
    paths.py           where it keeps calibrations and data
    defaults/          calibration data shipped with the package
  scripts/             command-line versions of the routines
  tests/
```

Names follow the rest of FLEX: the folder and the package are
`flex-<name>`, the Python module `flex_<name>`.

### How FLEX finds an app

The app declares itself in its `pyproject.toml` with two entry points:

```toml
[project.entry-points."flex.drivers"]
pulse_shaper = "flex_pulse_shaper.instrument:PulseShaper"

[project.entry-points."flex.apps"]
pulse-shaper = "flex_pulse_shaper:APP"
```

Once installed, `driver = "pulse_shaper"` works in `flex.toml`, `flex drivers`
lists it, and the program appears in `flex apps`, in the FLEX tray menu, and
as a shortcut with `flex shortcuts --app pulse-shaper`.

### The program and the station

An app **owns its hardware and serves it**, the way the LevyLab LabVIEW apps
serve the lock-in: its program opens the instruments, and runs a small station
server of its own (`flex.appkit.AppServer`) on a port of its own. FLEX's
station lists it with the `flex.remote` driver:

```toml
[instruments.piezo]
driver = "flex.remote"
address = "tcp://localhost:29520"
```

| App | Port (commands / events) |
|---|---|
| PiezoScanner | 29520 / 29521 |
| d-scan | 29522 / 29523 |
| Pulse shaper | 29524 / 29525 |

Every operation and parameter of the app's instrument appears in FLEX, so runs,
the dashboard and AI agents use the same setup the program shows, while the
program keeps working:

- **The run lease goes along.** While a run holds FLEX's station, it holds
  the app's server too: the program keeps showing live data, and its changes
  are refused (or its controls locked) with the name of the run. If FLEX's
  station disappears holding it, the app's server lets the lease run out and
  makes the instrument safe.
- **One line of commands.** The d-scan and pulse shaper windows work through
  their app's own server, so their commands queue with FLEX's. PiezoScanner's
  window reads its engine directly, for the full-rate scope, and shows scans
  FLEX starts as they build.
- **Starting and stopping.** An app started after FLEX asks FLEX to connect
  it; the dashboard's Setup, Apps tab shows which apps run and retries with
  Connect. Quitting an app takes its instrument out of FLEX until it runs
  again; `--headless` serves without a window, for overnight runs.

FLEX can also open an app's hardware itself (`driver = "pulse_shaper"`,
`"sphere.dscan"`, `"piezoscanner"`); the program then works through the
station. A program never opens the instruments while the station holds them.
A station can also *release* an instrument it opened, for another program to
use, and *acquire* it again afterwards.

The way to make both modes cheap is to let **the program talk to the
composite instrument, and only through its operations.** On its own, the
program makes its own instance and attaches the hardware it opens; through a
station, it is handed the station's proxy of the same class. Both have the
same operations, so everything above them (the window, the routines) is one
code path:

```python
from flex.appkit import open_instrument

shaper, station = open_instrument(PulseShaper, local=lambda: PulseShaper("shaper"),
                                  client="Pulse shaper app")
```

Three rules make this work:

- **Operations take and return plain data:** lists, numbers, dicts. A local
  call and a call through the station then return the same thing.
- **The state lives in the instrument:** levels, background, calibration.
  The program keeps only what it needs to draw, and reads the rest back.
- **Connecting hardware is not an operation.** The pulse shaper's
  `attach(slm=..., spectrometer=...)` is marked `@local`, so the program that
  holds the instrument object can use it and a station never offers it.

The pulse shaper's program and routines work through a small `Rig` over the
instrument, which turns lists into numpy arrays and bins spectra per stripe
locally. It is the same `Rig` in both modes. `flex new app` generates an app
built this way.

### A guide for AI agents

An app can ship a guide that tells an AI agent how to use its instruments:
how a request in the user's words maps to operations, what to ask when it is
ambiguous, and how to check the result. It is a Markdown file in the package,
named in the `APP` dict:

```python
APP = {"title": "Pulse shaper", "module": "flex_pulse_shaper", "guide": "guide.md", ...}
```

The MCP server's `guide` tool returns FLEX's run-writing guide followed by
the guide of every installed app. Write it for a capable reader who has never
seen the setup: the physics that matters, the units, the common requests and
what to send for each.

### Procedures

Operations of a composite should be short: set a pattern, take a spectrum,
apply a phase. Anything that takes many steps, such as a calibration or a
closed-loop optimisation, is a procedure: a function that takes the rig and
calls its operations. Procedures run in the program, or in a run script:

```python
from flex_pulse_shaper.rig import Context, Rig
from flex_pulse_shaper.routines.shaping import run_shape
from flex_pulse_shaper.shapes import ShapeSpec, design


def run(station, low=760, high=860):
    rig = Rig(station.shaper)
    d = design(ShapeSpec(band=(low, high), preset="Gaussian"), rig.pixelmap.wavelength())
    result = run_shape(rig, Context(), d, iterations=3)
    return {"rms": result.rms}
```

A long operation inside the instrument would hold its worker for minutes,
delaying an abort's cleanup and hiding progress from the run log.

### Installing an app

Apps are not installed with FLEX. From the checkout the installer made:

```powershell
pip install -e "$env:LOCALAPPDATA\flex\src\apps\flex-pulse-shaper"
```

```powershell
flex shortcuts --app pulse-shaper
```

### When an app should leave this repository

An app lives here while the people who maintain FLEX also maintain it and it
is used mainly in this lab, so that changes to both can be made and tested
together. Move it to its own repository when others start using or
contributing to it, or when it needs its own releases. With the layout above
that means moving one folder.
