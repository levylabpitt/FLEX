# Dashboard

The dashboard is the CLI's functionality in the browser: a single-page UI
served by a small web app in `flex-core` (the `[app]` extra). All logic lives in the
core services; the dashboard only exposes them.

It is served by the same process that runs this PC's station (see
[Processes and ports](architecture.md#processes-and-ports-on-a-lab-pc)):

```
flex serve               # station, runner and dashboard, in a console
flex app                 # the same as a desktop app: tray icon and window
pythonw -m flex app      # the same, with no console window at all
```

The installer puts a FLEX shortcut in the Start Menu and on the Desktop;
double-clicking it runs `flex app`. (`flex shortcuts` creates them again,
`flex shortcuts --remove` deletes them.)

`flex app` shows the dashboard in a window of its own. Closing the window
hides it and leaves the station running; the tray icon opens it again, and
"Quit FLEX" in the tray menu stops everything. `flex app --hidden` starts
with the tray icon only, which is what "Start with Windows" uses.

When the app starts, its window plays a short opening animation while the
station loads, then shows the dashboard. The animation is drawn by the page
from the logo's own shapes, so it is sharp at any window size. A click or a key press skips it. It
plays once per start: not when the window is reopened from the tray, not
with `--hidden`, and not in a browser.

Starting the app again while FLEX is running does not start a second
station. The window of the running app comes to the front. If FLEX was
started with `flex serve` and has no window, one opens onto it; closing that
window leaves the station running.

The same page is served at `http://127.0.0.1:8756` (`--port` to change), so
a browser works too: with `flex serve`, or from the tray menu's "Open in
browser". The window uses the system's web view (WebView2 on Windows). If
the `pywebview` package is missing, the tray icon opens the browser instead.
The header shows the station and runner status, with **Start** /
**Restart** / **Stop** for the station. If the station could not start, the
header shows why.

## Tabs

- **Station** (home): a live view of a station server. It shows this PC's
  station by default. To see another PC's, type its host and port
  (`ppms-pc`, `29500`) and press **Connect**; **This PC** switches back.
    - A card per instrument, built from the server's description of it.
      Settable parameters have an input, readable ones a live value, and
      array parameters such as a spectrum a live plot. Each parameter shows
      its limits. The instrument's operations are listed with their
      signature, whether they read or write, and their limits.
    - Three tiles: instruments, who has control (a run's lease, or free),
      and recent clients.
    - **Clients**: the PCs and programs the station has heard from in the
      last ten minutes. See [Who is using the station](station.md#who-is-using-the-station).
    - **Activity**: writes to the instruments as they happen, from any
      client: parameter sets, operations called, safe states applied.
  **Make safe** puts every instrument of the shown station in its
  [safe state](station.md#safe-state). It is accepted during a run.
- **Runs** — this PC's runner: recent runs with their status, the selected
  run's log, plots of any numeric arrays in its result, and **Abort** while
  it runs.
- **Config** — edits the active flex.toml directly, validated against the
  config schema before saving. Saving restarts an idle station so the edit
  applies; a running experiment is never aborted — you are told to restart
  the station after it ends.
- **Station** — start, stop and restart it, and **Release** an instrument so
  another program can open its hardware (**Acquire** connects it again).
- **Apps** — the installed [apps](apps.md): which run, and which this station uses.
- **Drivers** — every driver available in this environment, searchable;
  **Probe** connects one and queries its identity.
- **Experiments** — recent experiment records; click one for its
  measurements, data-file pointers, instruments, notes, cells and logs.

## Security

The dashboard is a localhost tool. It binds to `127.0.0.1`, and every
request's `Host` header is checked: anything other than
`localhost`/`127.0.0.1`/`[::1]` is rejected with 403, which blocks DNS
rebinding and cross-site requests against the local server.
