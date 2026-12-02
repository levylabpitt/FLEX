"""The ``flex`` command line."""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Column, Table

app = typer.Typer(help="FLEX: Framework for Laboratory EXperiments", no_args_is_help=True)
config_app = typer.Typer(help="Inspect and validate the active configuration", no_args_is_help=True)
new_app = typer.Typer(help="Scaffold new drivers, packages and apps", no_args_is_help=True)
app.add_typer(config_app, name="config")
app.add_typer(new_app, name="new")

console = Console()


# -- drivers ------------------------------------------------------------------


@app.command()
def drivers():
    """List every driver available in this environment."""
    from flex import components

    refs = components.available("drivers")
    if not refs:
        console.print("No drivers found. Install a driver package (e.g. flex-drivers) first.")
        return
    table = Table("Driver", "Class")
    for name in sorted(refs):
        table.add_row(name, refs[name])
    console.print(table)


@app.command()
def apps(
    open_app: str = typer.Option("", "--open", help="Start this app"),
    config: str = typer.Option(None, help="Config file the app should use (default: the active one)"),
):
    """List the installed FLEX apps, or start one with --open."""
    from flex import components

    if open_app:
        components.launch_app(open_app, config)
        console.print(f"Started {open_app}.")
        return
    found = components.apps()
    if not found:
        console.print("No apps installed. An app is a package in apps/, e.g. "
                      "pip install -e apps/flex-pulse-shaper")
        return
    table = Table("App", "Title", "Description")
    for name, info in sorted(found.items()):
        table.add_row(name, info["title"], info["description"])
    console.print(table)


# -- config -------------------------------------------------------------------


@config_app.command()
def show():
    """Show the active configuration (resolved)."""
    from flex.config import find_config, load_config

    source = find_config()
    cfg = load_config()
    console.print(f"[bold]Source:[/] {source or '(built-in defaults)'}")
    table = Table("Setting", "Value")
    table.add_row("lab.station", cfg.lab.station or "-")
    table.add_row("db.backend", cfg.db.backend)
    table.add_row("data.writer", cfg.data.writer)
    table.add_row("data.root", str(cfg.data.root))
    table.add_row("storage.backend", cfg.storage.backend)
    table.add_row("instruments", ", ".join(cfg.instruments) or "-")
    console.print(table)


@config_app.command()
def validate(path: str = typer.Argument(help="Configuration file (flex.toml)")):
    """Validate a configuration file: schema, and that its components resolve."""
    from flex import components
    from flex.config import load_config

    cfg = load_config(Path(path))
    console.print(f"[green]Schema OK[/] ({path})")
    checks = [("db", cfg.db.backend), ("writer", cfg.data.writer), ("storage", cfg.storage.backend)]
    if cfg.comms.backend != "none":
        checks.append(("comms", cfg.comms.backend))
    checks += [("drivers", inst.driver) for inst in cfg.instruments.values() if not inst.simulate]
    failures = 0
    for group, name in checks:
        try:
            components.resolve_driver(name) if group == "drivers" else components.resolve(group, name)
            console.print(f"  [green]ok[/]  {group}: {name}")
        except components.ComponentError as e:
            failures += 1
            console.print(f"  [red]!![/]  {group}: {name} — {e}")
    if failures:
        raise typer.Exit(1)


# -- browsing ------------------------------------------------------------


@app.command()
def experiments(
    user: str = typer.Option("", help="Filter by user"),
    last: int = typer.Option(20, help="Number of experiments to show"),
):
    """Browse recorded experiments."""
    from flex.config import load_config

    store = load_config().build_db()
    try:
        table = Table(Column("ID", no_wrap=True), "User", "Host", "Name", "Start", "End", "Instruments")
        for e in store.list_experiments(user=user or None, limit=last):
            names = [i.name for i in store.list_instruments(e.id)]
            table.add_row(
                e.id, e.user, e.host or "-", e.name or "-",
                str(e.start_time or "-"), str(e.end_time or "[running]"),
                ", ".join(names) or "-",
            )
        console.print(table)
    finally:
        store.close()


@app.command()
def measurements(experiment_id: str):
    """List the measurements (and data files) of an experiment."""
    from flex.config import load_config

    store = load_config().build_db()
    try:
        table = Table(Column("ID", no_wrap=True), "Name", "Start", "End", "Aborted", "File")
        for m in store.list_measurements(experiment_id):
            table.add_row(
                m.id, m.name or "-", str(m.start_time or "-"), str(m.end_time or "-"),
                "[red]yes[/]" if m.aborted else "no", m.file.uri if m.file else "-",
            )
        console.print(table)
        notes = store.list_notes(experiment_id)
        cells = store.list_cells(experiment_id)
        logs = store.list_logs(experiment_id)
        summary = ", ".join(
            f"{len(items)} {label}"
            for items, label in [(notes, "note(s)"), (cells, "cell(s)"), (logs, "log(s)")]
            if items
        )
        if summary:
            console.print(f"[dim]{summary}[/]")
    finally:
        store.close()


@app.command()
def instruments(probe: bool = typer.Option(False, "--probe", help="Connect and query *IDN*")):
    """List instruments configured on this PC ([instruments.*])."""
    from flex.config import load_config

    cfg = load_config()
    if not cfg.instruments:
        console.print("No instruments defined in the active configuration.")
        raise typer.Exit()
    table = Table("Instrument", "Driver", "Address", *(["IDN"] if probe else []))
    for name, inst in cfg.instruments.items():
        driver = "[dim]simulated[/]" if inst.simulate else inst.driver
        row = [name, driver, inst.address or "-"]
        if probe:
            try:
                with inst.build(name) as device:
                    idn = device.idn()
                row.append(f"[green]{idn.get('model') or 'ok'}[/]")
            except Exception as e:
                row.append(f"[red]{e}[/]")
        table.add_row(*row)
    console.print(table)


# -- scaffolding ----------------------------------------------------------------


@new_app.command("driver")
def new_driver(
    name: str = typer.Argument(help="Class name, e.g. Keithley2400"),
    protocol: str = typer.Option("visa", help="visa | tcp | serial | zmq"),
    out: Path = typer.Option(Path("."), help="Output directory"),
    tests: bool = typer.Option(True, "--tests/--no-tests", help="Also write test_<name>.py"),
):
    """Generate a driver, with its simulation and a test that passes on it."""
    from flex.cli.scaffold import driver_template, driver_test_template

    path = out / f"{name.lower()}.py"
    test = out / f"test_{name.lower()}.py"
    for target in (path, test) if tests else (path,):
        if target.exists():
            raise typer.BadParameter(f"{target} already exists")
    try:
        code = driver_template(name, protocol)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from None
    path.write_text(code, encoding="utf-8")
    console.print(f"[green]Created[/] {path}")
    if tests:
        test.write_text(driver_test_template(name), encoding="utf-8")
        console.print(f"[green]Created[/] {test}  (run it with: pytest {test})")


@new_app.command("app")
def new_app_cmd(
    name: str = typer.Argument(help='App name, e.g. "pulse-shaper" or "Pulse Shaper"'),
    out: Path = typer.Option(Path("apps"), help="Output directory"),
):
    """Generate a complete app: an instrument with its simulation, a window, a guide and tests."""
    from flex.cli.scaffold import app_names, create_app

    try:
        names = app_names(name)
        root = create_app(name, out)
    except (ValueError, FileExistsError) as e:
        raise typer.BadParameter(str(e)) from None
    console.print(f"[green]Created[/] {root}")
    console.print(f"  try it:   python -m {names['module']} --sim   (after: pip install -e {root})")
    console.print(f"  test it:  pytest {root / 'tests'}")


@new_app.command("package")
def new_package(
    name: str = typer.Argument(help="Package name, e.g. flex-drivers-mylab"),
    out: Path = typer.Option(Path("."), help="Output directory"),
):
    """Generate an installable driver package skeleton."""
    from flex.cli.scaffold import create_package

    if (out / name).exists():
        raise typer.BadParameter(f"{out / name} already exists")
    root = create_package(name, out)
    console.print(f"[green]Created[/] {root} (install with: pip install -e {root})")


# -- station and runs -----------------------------------------------------------


@app.command()
def serve(
    config: str = typer.Option(None, help="Config file (default: the active flex.toml)"),
    quiet: bool = typer.Option(False, "--quiet", help="No console output; see serve.log"),
    dashboard: bool = typer.Option(True, "--dashboard/--no-dashboard", help="Also serve the dashboard"),
    port: int = typer.Option(8756, help="Dashboard port"),
):
    """Run this PC's station: its instruments as a server, the script runner, and the dashboard."""
    import sys

    from flex.host import Host, serve_dashboard
    from flex.log import get_logger

    sys.excepthook = lambda *exc: get_logger("serve").critical("flex serve crashed", exc_info=exc)
    say = (lambda *args: None) if quiet else console.print
    host = Host(config)
    web = None
    try:
        if not host.start():
            say(f"[red]The station did not start:[/] {host.error}")
            if not dashboard:
                raise typer.Exit(1)
        else:
            station, server = host.station, host.server
            table = Table("Instrument", "Class", "Address", "Logged")
            for name, inst in station.instruments.items():
                params, interval = server.monitor.get(name, ([], 0))
                logged = f"{', '.join(params)} [dim]@{interval:g}s[/]" if params else "-"
                table.add_row(name, type(inst).__name__, inst.address or "-", logged)
            for name, error in station.failed.items():
                table.add_row(name, f"[red]failed: {error}[/]", "-", "-")
            say(table)
            scope = "the network, token required" if server.token else "this PC only"
            say(f"[green]Serving station '{station.name}'[/] on port {server.port} "
                f"(events on {server.pub_port}) to {scope}.")
            if host.runner:
                say(f"[green]Running scripts[/] on port {host.runner.port}; stopping aborts a running script.")
        if dashboard:
            try:
                web = serve_dashboard(host, port)
                say(f"[green]Dashboard[/] on http://127.0.0.1:{port}")
            except ImportError as e:
                say(f"[yellow]No dashboard:[/] {e}")
        say("Ctrl-C to stop.")
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        if web is not None:
            web.should_exit = True
        host.stop()


@app.command()
def monitor(
    parameter: str = typer.Argument(None, help='Full parameter name, e.g. "spectrometer.spectrum"'),
    last: int = typer.Option(20, help="Number of rows to show"),
    follow: bool = typer.Option(False, "--follow", help="Stream live events from a running server"),
    address: str = typer.Option("", help="Server address for --follow (default: the local server)"),
):
    """Browse background-logged parameter values, or stream them live."""
    from flex.config import load_config

    cfg = load_config()
    if follow:
        from flex.client import connect

        target = address or f"tcp://localhost:{cfg.server.port}"
        station = connect(target, timeout=3.0, token=cfg.server.token, client="flex monitor")

        def show(event: dict) -> None:
            if parameter and event.get("parameter") != parameter:
                return
            when = datetime.fromtimestamp(event["ts"]).strftime("%H:%M:%S")
            value, unit = _short(event.get("value")), event.get("unit", "")
            console.print(f"[dim]{when}[/] {event['parameter']} = {value} {unit}".rstrip())

        station.subscribe(show)
        console.print(f"[green]Following {target}[/] (Ctrl-C to stop)")
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            station.close()
        return

    store = cfg.build_db()
    try:
        rows = store.list_monitor(parameter or None, limit=last)
        if not rows:
            console.print("Nothing logged yet. Add `log = [...]` to an [instruments.*] "
                          "entry and run `flex serve`.")
            return
        table = Table("Time", "Station", "Parameter", "Value", "Unit")
        for r in rows:
            table.add_row(str(r.time or "-"), r.station or "-", r.parameter, _short(r.value), r.unit)
        console.print(table)
    finally:
        store.close()


def _runner_client(address: str):
    from flex.config import load_config
    from flex.runner import RunClient

    cfg = load_config()
    return RunClient(address or f"tcp://localhost:{cfg.runner.port}", timeout=3.0, token=cfg.server.token)


@app.command()
def safe(address: str = typer.Option("", help="Station address (default: the local station)")):
    """Put every instrument of the station in its safe state. Works during a run."""
    from flex.client import connect
    from flex.config import load_config

    cfg = load_config()
    with connect(address or f"tcp://localhost:{cfg.server.port}", timeout=3.0,
                 token=cfg.server.token, client="flex safe") as station:
        station.safe()
        console.print(f"Safe state requested for: {', '.join(station.instruments) or 'no instruments'}. "
                      "An instrument busy with a long command is made safe when it returns.")


@app.command()
def run(
    script: Path = typer.Argument(..., exists=True, dir_okay=False, help="Python file defining run(station, **params)"),
    param: list[str] = typer.Option([], "--param", "-p", help="Parameter as key=value (value is JSON if it parses)"),
    entry: str = typer.Option("run", help="Function to call"),
    follow: bool = typer.Option(True, "--follow/--detach", help="Print the log until the run ends"),
    address: str = typer.Option("", help="Runner address (default: the local runner)"),
):
    """Submit a script to the runner."""
    import json

    params = {}
    for item in param:
        key, _, raw = item.partition("=")
        try:
            params[key] = json.loads(raw)
        except ValueError:
            params[key] = raw
    client = _runner_client(address)
    try:
        rec = client.submit(script.read_text(encoding="utf-8"), entry=entry, params=params,
                            name=script.stem, origin="cli")
        console.print(f"[green]Started[/] {rec['id']}")
        if not follow:
            return
        try:
            rec = client.wait(rec["id"], on_log=console.print)
        except KeyboardInterrupt:
            console.print(f"Detached; the run continues. `flex abort {rec['id']}` to stop it.")
            return
        color = "green" if rec["status"] == "done" else "red"
        console.print(f"[{color}]{rec['status']}[/]" + (f": {rec['error']}" if rec["error"] else ""))
    finally:
        client.close()


@app.command()
def runs(
    last: int = typer.Option(10, help="Number of runs to show"),
    address: str = typer.Option("", help="Runner address (default: the local runner)"),
):
    """List recent runs."""
    client = _runner_client(address)
    try:
        table = Table("Run", "Name", "Status", "Started", "Took")
        for r in client.runs(last):
            took = f"{(r['finished'] - r['started']):.0f}s" if r["finished"] else "-"
            table.add_row(r["id"], r["name"] or r["entry"], r["status"],
                          datetime.fromtimestamp(r["started"]).strftime("%m-%d %H:%M:%S"), took)
        console.print(table)
    finally:
        client.close()


@app.command()
def abort(
    run_id: str = typer.Argument(None, help="Run id (default: the running one)"),
    address: str = typer.Option("", help="Runner address (default: the local runner)"),
):
    """Stop the running script (its finally-blocks get to run)."""
    client = _runner_client(address)
    try:
        client.abort(run_id)
        console.print("Abort requested.")
    finally:
        client.close()


@app.command()
def approve(
    run_id: str = typer.Argument(..., help="A run that is waiting for approval (see `flex runs`)"),
    address: str = typer.Option("", help="Runner address (default: the local runner)"),
):
    """Start a run that is waiting for approval. Read its script first: `flex runs` lists it,
    the dashboard shows it."""
    client = _runner_client(address)
    try:
        rec = client.approve(run_id)
        console.print(f"Run {rec['id']} started.")
    except Exception as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(1) from None
    finally:
        client.close()


@app.command()
def reject(
    run_id: str = typer.Argument(..., help="A run that is waiting for approval"),
    reason: str = typer.Option("", help="Why, for whoever submitted it"),
    address: str = typer.Option("", help="Runner address (default: the local runner)"),
):
    """Refuse a run that is waiting for approval; it never starts."""
    client = _runner_client(address)
    try:
        rec = client.reject(run_id, reason)
        console.print(f"Run {rec['id']} rejected.")
    except Exception as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(1) from None
    finally:
        client.close()


def _short(value, width: int = 60) -> str:
    text = repr(value)
    return text if len(text) <= width else f"{text[:width]}… ({len(text)} chars)"


@app.command("app")
def tray(
    port: int = typer.Option(8756, help="Dashboard port"),
    hidden: bool = typer.Option(False, "--hidden", help="Start with the tray icon only, no window"),
    config: str = typer.Option(None, help="Config file (default: the active flex.toml)"),
):
    """`flex serve` as a desktop app: a tray icon and the dashboard in its own window."""
    from flex.tray import run

    run(port, hidden=hidden, config=config)


@app.command()
def shortcuts(
    remove: bool = typer.Option(False, "--remove", help="Delete the shortcuts instead"),
    desktop: bool = typer.Option(True, "--desktop/--no-desktop", help="Also put one on the Desktop"),
    app_name: str = typer.Option("", "--app", help="An installed app (see `flex apps`) instead of FLEX"),
):
    """Create Start Menu and Desktop shortcuts that start FLEX, or an app (Windows)."""
    from flex import shortcuts as links

    try:
        done = links.remove(app=app_name) if remove else links.create(desktop=desktop, app=app_name)
    except Exception as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(1) from None
    for link in done:
        console.print(f"{'Removed' if remove else 'Created'} {link}")
    if not done:
        console.print("Nothing to remove.")


@app.command()
def version():
    """Show versions of every installed FLEX package."""
    from importlib import metadata

    known = ["flex", "flex-core", "flex-exp", "flex-drivers", "flex-nextcloud", "flex-asana"]
    table = Table("Package", "Version")
    for name in known:
        try:
            table.add_row(name, metadata.version(name))
        except metadata.PackageNotFoundError:
            pass
    console.print(table)
