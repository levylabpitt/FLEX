"""What an AI agent can do with a FLEX station, as plain Python.

:class:`Bench` is a client of the station server and the runner, like the
dashboard and the ``flex`` command. It adds no abilities of its own and
removes some: it cannot set a parameter or call a write operation directly.
Everything that changes an instrument goes into a run, which the station
holds for a person's approval (``[runner] approval``), runs under a lease,
checks against its limits, and follows with the safe state if it fails.

:mod:`flex_mcp.server` exposes these methods as MCP tools.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from flex.client import RemoteStation
from flex.config import FlexConfig, load_config
from flex.runner import TERMINAL, RunClient

#: How this client is listed on the station, and where its runs come from.
CLIENT = "ELVIS (AI agent)"
ORIGIN = "mcp"
#: Arrays longer than this are summarised instead of returned in full.
LONGEST_ARRAY = 2000
#: Live viewer windows open at once, and how long one has to fail before it counts as up.
MAX_VIEWERS = 3
VIEWER_STARTUP_S = 2.0
_LOCAL = {"localhost", "127.0.0.1", "::1", "*", "0.0.0.0"}


class Bench:
    def __init__(self, config: FlexConfig | str | Path | None = None, *, station: str = "",
                 runner: str = "", token: str | None = None):
        """By default this PC's station and runner, from the active flex.toml.
        ``station`` / ``runner`` / ``token`` point at another PC's."""
        self.config = config if isinstance(config, FlexConfig) else load_config(config)
        self.station_address = station or f"tcp://127.0.0.1:{self.config.server.port}"
        self.runner_address = runner or f"tcp://127.0.0.1:{self.config.runner.port}"
        self.token = self.config.server.token if token is None else token
        self._viewers: list[subprocess.Popen] = []

    # -- connections: one per request, so a restarted station is simply found again ----

    @contextmanager
    def _station(self) -> Iterator[RemoteStation]:
        try:
            station = RemoteStation(self.station_address, timeout=10.0, token=self.token, client=CLIENT)
        except TimeoutError:
            raise RuntimeError(
                f"No FLEX station answers at {self.station_address}. FLEX has to be running on "
                "that PC (the FLEX app, or `flex serve`); ask the user to start it.") from None
        try:
            yield station
        finally:
            station.close()

    @contextmanager
    def _runs(self) -> Iterator[RunClient]:
        try:
            client = RunClient(self.runner_address, timeout=10.0, token=self.token)
        except TimeoutError:
            raise RuntimeError(
                f"No FLEX runner answers at {self.runner_address}. FLEX has to be running, with "
                "`[runner] enabled` on; ask the user to start it.") from None
        try:
            yield client
        finally:
            client.close()

    # -- looking ---------------------------------------------------------------------

    def describe(self) -> dict[str, Any]:
        """The station as it is now: instruments, their parameters and operations with
        units and limits, who has control, and what failed to load."""
        with self._station() as station:
            info = station.describe(methods=True)
        instruments = {}
        for name, inst in info["instruments"].items():
            instruments[name] = {
                "driver": inst["class"],
                "parameters": {
                    p: {"unit": m["unit"], "readable": m["gettable"], "settable": m["settable"],
                        "limits": m["limits"], "last_value": _shorten(m["cache"]), "about": m["doc"]}
                    for p, m in inst["parameters"].items()
                },
                "operations": {
                    op: {"signature": m["signature"], "changes_the_instrument": not m["read"],
                         "limits": m["limits"], "about": m["doc"]}
                    for op, m in inst.get("methods", {}).items()
                },
            }
        return {
            "station": info["station"],
            "instruments": instruments,
            "failed_to_load": info.get("failed", {}),
            "controlled_by_run": info.get("lease"),
            "runs_need_approval": ORIGIN in self.config.runner.approval,
        }

    def read(self, instrument: str, parameter: str) -> dict[str, Any]:
        """Read one parameter from the instrument, now."""
        with self._station() as station:
            param = self._instrument(station, instrument).parameters.get(parameter)
            if param is None:
                raise KeyError(f"{instrument} has no parameter '{parameter}' "
                               f"(it has: {', '.join(station.instruments[instrument].parameters) or 'none'})")
            return {"value": _shorten(param.get()), "unit": param.unit}

    def call_read(self, instrument: str, operation: str, args: list | None = None,
                  kwargs: dict | None = None) -> Any:
        """Call an operation that only reads. One that changes the instrument is refused:
        that belongs in a run."""
        with self._station() as station:
            inst = self._instrument(station, instrument)
            meta = inst.methods().get(operation)
            if meta is None:
                raise KeyError(f"{instrument} has no operation '{operation}' "
                               f"(it has: {', '.join(inst.methods()) or 'none'})")
            if not meta["read"]:
                raise PermissionError(
                    f"{instrument}.{operation} changes the instrument. It cannot be called directly; "
                    "put it in a script and submit that as a run.")
            return _shorten(inst.call(operation, *(args or []), **(kwargs or {})))

    @staticmethod
    def _instrument(station: RemoteStation, name: str):
        if name not in station.instruments:
            raise KeyError(f"No instrument '{name}' (the station has: "
                           f"{', '.join(station.instruments) or 'none'})")
        return station.instruments[name]

    # -- windows on this PC -------------------------------------------------------------

    def open_live_view(self, instrument: str = "", iv: tuple[int, int] | None = None,
                       points: int = 20) -> dict[str, Any]:
        """Open the lock-in's live viewer in a window on this PC. It only reads the lock-in's
        stream, so it needs no run and no approval. ``iv=(ai, ao)`` plots AI ``ai``
        against AO ``ao`` as a sweep runs."""
        with self._station() as station:
            if not instrument:
                found = [n for n, i in station.instruments.items() if "get_stream_address" in i.methods()]
                if not found:
                    raise LookupError("this station has no lock-in with a live stream "
                                      "(the LevyLab Multichannel Lock-in, 3.11 or later)")
                if len(found) > 1:
                    raise LookupError(f"the station has several lock-ins ({', '.join(found)}): say which")
                instrument = found[0]
            inst = self._instrument(station, instrument)
            if "get_stream_address" not in inst.methods():
                raise ValueError(f"{instrument} has no live stream to show")
            address = inst.call("get_stream_address")
        parts = urlsplit(address)
        host, port = parts.hostname or "localhost", parts.port
        station_host = urlsplit(self.station_address).hostname or "localhost"
        if host in _LOCAL and station_host not in _LOCAL:
            host = station_host  # "localhost" on the station's PC, which is another one
        args = ["--host", host, "--port", str(port)]
        if iv:
            args += ["--iv", str(int(iv[0])), str(int(iv[1])), "--points", str(int(points))]
        self._viewers = [v for v in self._viewers if v.poll() is None]
        if len(self._viewers) >= MAX_VIEWERS:
            raise RuntimeError(f"{len(self._viewers)} live viewers are already open; "
                               "ask the user to close one first")
        viewer = _launch_viewer(args)
        self._viewers.append(viewer)
        return {"opened": True, "instrument": instrument, "stream": f"tcp://{host}:{port}",
                "showing": f"AI{iv[0]} against AO{iv[1]} (I-V)" if iv else "AI buffers and their means",
                "note": "The window is on this PC's screen. It only reads; the user closes it."}

    # -- acting, through runs -----------------------------------------------------------

    def submit(self, script: str, params: dict | None = None, name: str = "") -> dict[str, Any]:
        """Hand a script to the runner. With approval on, it waits for a person."""
        with self._runs() as runs:
            rec = runs.submit(script, params=params or {}, name=name, origin=ORIGIN)
        return _run(rec)

    def run(self, run_id: str, since_line: int = 0) -> dict[str, Any]:
        """A run's status, result and log (the lines after ``since_line``)."""
        with self._runs() as runs:
            return _run(runs.run(run_id, since_line), log=True)

    def wait(self, run_id: str, timeout: float = 60.0) -> dict[str, Any]:
        """Wait up to ``timeout`` seconds for a run to end; returns where it stands either way."""
        deadline = time.monotonic() + max(0.0, min(timeout, 600.0))
        with self._runs() as runs:
            while True:
                rec = runs.run(run_id)
                if rec["status"] in TERMINAL or time.monotonic() >= deadline:
                    return _run(rec, log=True)
                time.sleep(0.5)

    def runs(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._runs() as runs:
            return [_run(r) for r in runs.runs(limit)]

    def abort(self) -> dict[str, Any]:
        """Stop the run in progress. Its cleanup runs, then the station's safe state."""
        with self._runs() as runs:
            return runs.abort()

    def safe(self) -> dict[str, Any]:
        """Put every instrument in its safe state. Never refused."""
        with self._station() as station:
            station.safe()
            return {"safe_state_requested_for": list(station.instruments)}

    # -- records ---------------------------------------------------------------------

    def experiments(self, limit: int = 10) -> list[dict[str, Any]]:
        store = self.config.build_db()
        try:
            return [_record(e, drop=("config",)) for e in store.list_experiments(limit=limit)]
        finally:
            store.close()

    def experiment(self, experiment_id: str) -> dict[str, Any]:
        """One experiment with its measurements and where each data file is."""
        store = self.config.build_db()
        try:
            exp = store.get_experiment(experiment_id)
            if exp is None:
                raise KeyError(f"No experiment '{experiment_id}'")
            return {
                **_record(exp, drop=("config",)),
                "measurements": [_record(m) for m in store.list_measurements(experiment_id)],
                "instruments": [_record(i) for i in store.list_instruments(experiment_id)],
                "notes": [_record(n) for n in store.list_notes(experiment_id)],
            }
        finally:
            store.close()

    @staticmethod
    def guide() -> str:
        """How to write a run script for FLEX (the text of the ``flex-run`` skill), followed
        by the guide of every installed app that has one."""
        text = files("flex_mcp").joinpath("skills/flex-run/SKILL.md").read_text(encoding="utf-8")
        if text.startswith("---"):  # the skill's front matter is for skill loaders, not readers
            text = text.split("---", 2)[2]
        parts = [text.strip()]
        from flex.components import apps

        for _name, info in sorted(apps().items()):
            if not info.get("guide"):
                continue
            try:
                parts.append(files(info["module"]).joinpath(info["guide"]).read_text(encoding="utf-8").strip())
            except Exception:  # an app whose guide cannot be read: the rest still helps
                continue
        return "\n\n---\n\n".join(parts)

    # -- documentation: FLEX's own pages and each app's guide ---------------------------

    @staticmethod
    def doc_pages() -> dict[str, tuple[str, str]]:
        """``{id: (title, text)}`` of FLEX's documentation and every installed app's guide
        and README. The docs come from the checkout FLEX is installed from; the app
        guides from the apps themselves."""
        pages: dict[str, tuple[str, str]] = {}
        root = _docs_root()
        if root is not None:
            for path in sorted(root.rglob("*.md")):
                text = path.read_text(encoding="utf-8")
                pages[path.relative_to(root).with_suffix("").as_posix()] = (_title(text, path.stem), text)
        from flex.components import apps

        for name, info in sorted(apps().items()):
            module = info.get("module")
            if not module:
                continue
            for kind, file in (("guide", info.get("guide")), ("readme", "README.md")):
                text = _read_package_file(module, file) if file else None
                if text:
                    pages[f"apps/{name}/{kind}"] = (f"{info.get('title', name)}: {_title(text, kind)}", text)
        return pages

    @staticmethod
    def docs(topic: str = "", query: str = "") -> dict[str, Any]:
        """The list of pages; one page by id (or a word of its title); or, with ``query``,
        the pages that mention every word of it, with the lines that do."""
        pages = Bench.doc_pages()
        if topic:
            key = topic.strip().lower().removesuffix(".md")
            hit = next((i for i in pages if i.lower() == key), None) or next(
                (i for i, (title, _) in pages.items() if key in i.lower() or key in title.lower()), None)
            if hit is None:
                raise KeyError(f"no page '{topic}'; call docs() for the list")
            title, text = pages[hit]
            return {"id": hit, "title": title, "text": text}
        if query:
            words = [w.lower() for w in query.split() if w]
            found = []
            for i, (title, text) in pages.items():
                low = text.lower()
                if all(w in low for w in words):
                    lines = [ln.strip() for ln in text.splitlines() if any(w in ln.lower() for w in words)]
                    found.append({"id": i, "title": title, "lines": lines[:8]})
            return {"query": query, "pages": found[:15]}
        return {"pages": [{"id": i, "title": title} for i, (title, _) in pages.items()],
                "docs_found": _docs_root() is not None}


def _run(rec: dict, *, log: bool = False) -> dict[str, Any]:
    out = {
        "id": rec["id"], "name": rec["name"], "status": rec["status"], "params": rec["params"],
        "error": rec.get("error"), "result": _shorten(rec.get("result")),
        "experiments": rec.get("experiments") or [],
    }
    if log:
        out.update(log=rec.get("log", []), log_lines=rec.get("lines", 0))
    out["what_now"] = {
        "pending": "Waiting for a person to approve it in the FLEX dashboard (Runs tab) or with "
                   f"`flex approve {rec['id']}`. Tell the user, then wait for the run.",
        "running": "Running. Wait for it, or read its log.",
        "done": "Finished. The result and log are final.",
        "failed": "The script raised an error; the station applied its safe state. Read the log.",
        "aborted": "It was aborted; the station applied its safe state.",
        "interrupted": "FLEX stopped while it ran. Its outcome is unknown.",
        "rejected": "A person rejected it. It did not run. Ask the user what to change.",
    }.get(rec["status"], "")
    return out


def _record(record: Any, drop: tuple[str, ...] = ()) -> dict[str, Any]:
    return {k: _plain(v) for k, v in dataclasses.asdict(record).items() if k not in drop}


def _plain(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _shorten(value: Any) -> Any:
    """Long arrays as a summary: an agent needs their shape, not thousands of numbers."""
    if isinstance(value, dict):
        return {k: _shorten(v) for k, v in value.items()}
    if isinstance(value, list) and len(value) > LONGEST_ARRAY:
        numbers = [v for v in value if isinstance(v, (int, float)) and not isinstance(v, bool)]
        summary: dict[str, Any] = {"array_of": len(value), "first": value[:20], "last": value[-20:]}
        if len(numbers) == len(value):
            summary.update(min=min(numbers), max=max(numbers))
        return summary
    return value


def _launch_viewer(args: list[str]) -> subprocess.Popen:
    """Start the viewer as its own process, detached from this server: its output must
    not reach the MCP connection (stdio), and it outlives a restart of the server. If
    it fails to start, its error is raised here."""
    for module in ("flex_drivers.levylab.lockin_live", "pyqtgraph", "PySide6"):
        if importlib.util.find_spec(module) is None:
            raise RuntimeError(f"the live viewer needs {module}; install FLEX's apps (flex-core[gui])")
    log = Path(tempfile.gettempdir()) / f"flex-lockin-live-{os.getpid()}-{time.time_ns()}.log"
    flags: dict[str, Any] = {}
    if sys.platform == "win32":
        flags["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        flags["start_new_session"] = True
    with open(log, "wb") as out:
        viewer = subprocess.Popen([sys.executable, "-m", "flex_drivers.levylab.lockin_live", *args],
                                  stdin=subprocess.DEVNULL, stdout=out, stderr=out, **flags)
    try:
        viewer.wait(VIEWER_STARTUP_S)
    except subprocess.TimeoutExpired:
        return viewer  # still running: the window is up
    error = log.read_text(errors="replace").strip().splitlines()
    raise RuntimeError("the live viewer closed at once: " + (error[-1] if error else f"exit {viewer.returncode}"))


def _docs_root() -> Path | None:
    """The ``docs`` folder of the checkout FLEX is installed from (the installer keeps one),
    found by walking up from the ``flex`` package to the folder that has ``mkdocs.yml``."""
    import flex

    for parent in Path(flex.__file__).resolve().parents:
        if (parent / "mkdocs.yml").is_file() and (parent / "docs").is_dir():
            return parent / "docs"
    return None


def _title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def _read_package_file(module: str, name: str) -> str | None:
    """A file inside an app's package, or (for a README) beside its ``src`` folder."""
    try:
        path = files(module).joinpath(name)
        if path.is_file():
            return path.read_text(encoding="utf-8")
        here = Path(str(files(module)))
        for parent in list(here.parents)[:3]:
            if (parent / name).is_file() and (parent / "pyproject.toml").is_file():
                return (parent / name).read_text(encoding="utf-8")
    except Exception:  # an app whose files cannot be read: the rest still helps
        return None
    return None
