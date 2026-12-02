# CLI reference

Every command of the `flex` command-line tool. Global behavior: running
`flex` with no arguments prints help. `python -m flex` runs the same CLI.

## Drivers

| Command | Does |
|---|---|
| `flex drivers` | List every driver available in this environment and the class it resolves to. |

## Configuration

| Command | Does |
|---|---|
| `flex config show` | Print the resolved active configuration and its source file. |
| `flex config validate <path>` | Check a config file: schema, then whether its db/writer/storage/comms components and instrument drivers resolve in this environment. |

## Records

| Command | Does |
|---|---|
| `flex experiments` | Browse recorded experiments. `--user <name>` filters; `--last <n>` limits (default 20). |
| `flex measurements <experiment-id>` | List an experiment's measurements (times, aborted flag, data file) and its note, cell and log counts. |
| `flex instruments` | List the instruments configured in the active `[instruments.*]` blocks. `--probe` connects each one and shows its identity (or the error). |

## Scaffolding

| Command | Does |
|---|---|
| `flex new driver <Name>` | Write a driver `<name>.py` and its test `test_<name>.py` in the current directory. The driver has an example parameter with limits, a limited write operation, a read operation, a safe state and a simulation; the test runs `flex.testing.check_driver_class` on the simulation and passes as generated. `--protocol visa\|tcp\|serial\|zmq` picks the base class (default `visa`); `--no-tests` skips the test; `--out <dir>` changes the destination. Refuses to overwrite. |
| `flex new package <name>` | Create an installable driver-package skeleton (`pyproject.toml`, `src/<module>/__init__.py`, `tests/`). `--out <dir>` changes the destination. Its drivers are named in flex.toml as `driver = "<module>.<file>:<Class>"`. |
| `flex new app <name>` | Create a complete app in `apps/flex-<name>` (`--out <dir>` to change): a composite instrument with its simulation, a window that works on its own and through a FLEX station, a guide for AI agents, tests, and the entry points FLEX finds it by. It runs on its simulation as generated. Refuses an existing folder. See [Write an app](../tutorials/write-an-app.md). |

See [Write a driver](../tutorials/write-a-driver.md) and [Write an app](../tutorials/write-an-app.md).

## Station and runs

| Command | Does |
|---|---|
| `flex serve` | Run this PC's station in one process: the `[instruments.*]` as a server (`[server] port`, default 29500, events on port+1), the script runner (`[runner] port`, default 29510, unless `[runner] enabled = false`), and the dashboard on `http://127.0.0.1:8756`. The station listens on this PC only unless `[server] token` is set. `--config <path>` picks the config; `--no-dashboard` leaves the dashboard out; `--port` moves it; `--quiet` suppresses console output (the log is `<data root>/serve.log`). Ctrl-C stops everything. |
| `flex safe` | Put every instrument of the station in its safe state. Accepted during a run. `--address` targets another station. |
| `flex monitor [parameter]` | Browse background-logged values (newest first, `--last <n>`). `--follow` streams live events from a running server instead (`--address` for a remote one). |
| `flex run <script.py>` | Submit a script defining `run(station, **params)` to the runner and print its log until it ends. `-p key=value` passes a parameter (JSON if it parses); `--entry` names another function; `--detach` returns right after submitting; `--address` targets another runner. Ctrl-C detaches; the run continues. |
| `flex runs` | List recent runs (`--last <n>`, default 10; `--address`). |
| `flex abort [run-id]` | Stop the running script; its `finally` blocks run. `--address` targets another runner. |
| `flex approve <run-id>` | Start a run that is waiting for approval (one submitted by an AI agent). Read its script first, in the dashboard's Runs tab. |
| `flex reject <run-id>` | Refuse a waiting run; it never starts. `--reason "..."` is passed back to whoever submitted it. |

## App & version

| Command | Does |
|---|---|
| `flex app` | `flex serve` as a desktop app: the same single process, with a tray icon and the dashboard in its own window. Closing the window hides it; the tray menu opens it again, opens the dashboard in a browser, restarts or stops the station, sets it to start with Windows, and quits. `--hidden` starts with the tray icon only; `--config <path>` picks the config; `--port` moves the dashboard. Starting it while FLEX is already running never starts a second station: the running app's window comes to the front, or, if FLEX was started with `flex serve`, a window opens onto it. Needs `flex-core[app]`; `pythonw -m flex app` runs it without a console. |
| `flex shortcuts` | Create a shortcut in the Start Menu and on the Desktop that starts FLEX with a double click, without a console (Windows). The installer runs this. `--app <name>` makes one for an installed app instead; `--no-desktop` skips the Desktop; `--remove` deletes them. |
| `flex apps` | List the installed apps (see [Apps](../concepts/apps.md)). `--open <name>` starts one. |
| `flex version` | Show the version of every installed FLEX package. |

## AI agents

`flex-mcp` (from the `flex-mcp` package) starts the MCP server that lets an AI agent read
the station and submit runs. An MCP client starts it; see [AI agents](../concepts/agents.md).
