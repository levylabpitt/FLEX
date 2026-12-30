"""The recorder as a FLEX instrument: the lock-in's stream recorded to TDMS, sweeps, and values
of other instruments beside them.

It keeps its settings in a file and records without a window. :mod:`flex_lockin_recorder.service`
runs it in a process of its own and serves it to the window and to FLEX.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import numpy as np

from flex.config import load_config
from flex.instrument import Instrument, limits, local, read
from flex.instrument.rules import as_validator
from flex_drivers.levylab.lockin import Lockin
from flex_lockin_recorder import metadata, wiring
from flex_lockin_recorder.connections import Connection, drivers, explain, pick, values
from flex_lockin_recorder.recorder import Column, Recorder

VERSION = version("flex-lockin-recorder")
LOCKIN_CHECK = 2.0  # s
DETAILS_EVERY = 2.0  # s, for the lock-in's settings
MAX_ROWS = 20000  # kept for the plots; older ones are thinned out
CHUNK = 2000  # rows per reply
MAX_VOLTS = 10.0
INTERVALS = (0.05, 86400)  # s per row
PATTERNS = ("Ramp /", "Ramp /\\", "Smooth Ramp _/", "Smooth Ramp _/\\_", "Table")  # as the lock-in names them
DEFAULTS = {"lockin": "tcp://localhost:29170", "stream_port": 29169, "folder": "", "name": "", "interval": 1.0,
            "refresh": 0.5, "comments": "",
            "sweep": {"sweepTime": 30.0, "initialWaitTime": 1.0, "returnToStart": False,
                      "sweepChannels": [{"Enable?": True, "Channel": 1, "Start": 0.0, "End": 0.0,
                                         "Pattern": "Ramp /", "Table": []}]},
            "wiring": wiring.NOT_WIRED, "instruments": [], "columns": []}
log = logging.getLogger("flex_lockin_recorder")


class RecorderError(RuntimeError):
    """The recorder could not do what was asked."""


class Reading:
    """One function of an instrument, called once for all the columns taken from its reply."""

    def __init__(self, call: Callable[[], object]):
        self._call = call
        self._lock = threading.Lock()
        self._at = float("-inf")
        self._reply: object = None
        self._error: Exception | None = None

    def get(self, max_age: float) -> object:
        with self._lock:
            if time.monotonic() - self._at > max_age:
                try:
                    self._reply, self._error = self._call(), None
                except Exception as e:
                    self._error = e
                self._at = time.monotonic()
            if self._error:
                raise self._error
            return self._reply


class LockinRecorder(Instrument):
    """Records the Multichannel Lock-in (3.11 or later) to TDMS, and takes sweeps."""

    def __init__(self, name: str = "recorder", settings_file: Path | None = None, *, simulate: bool = False):
        super().__init__(name)
        self._sim = None
        if simulate:
            from flex_lockin_recorder.sim import SimulatedLockin

            self._sim = SimulatedLockin()
        self._file = settings_file
        self._settings = {**DEFAULTS, **self._read_settings()}
        self._control_experiment = metadata.control_experiment()
        self._stopping = threading.Event()
        self._lock = threading.RLock()  # for the recorder, rows, events and columns
        self._recorder: Recorder | None = None
        self._lockin = {"connected": False, "state": None, "version": None, "fs_out": None, "error": ""}
        self._details: dict = {}
        self._readings: dict[str, Reading] = {}
        self._lockin_now = threading.Event()
        self._rows: list[tuple[int, dict[str, float | str]]] = []
        self._row_count = 0
        self._events: deque[tuple[int, str]] = deque(maxlen=500)
        self._event_count = 0
        self._sweep = {"number": 0, "running": False, "config": None, "path": None, "error": None, "stopped": False,
                       "began": 0.0}
        self._stop_sweep = threading.Event()
        self._sweep_thread: threading.Thread | None = None
        self._id = time.time_ns()
        self.polled_at = time.monotonic()
        self.quitting = False
        #: who holds the recorder (a FLEX run), told to the window; set by the service
        self.held_by: Callable[[], str | None] = lambda: None

        self.add_parameter("recording", getter=lambda: self.recording, doc="Whether the time log is written")
        self.add_parameter("sweeping", getter=lambda: self._sweep["running"], doc="Whether a sweep runs")
        self.add_parameter("rows", getter=lambda: self._recorder.rows_logged if self._recorder else 0,
                           doc="Rows in the time log")
        self.add_parameter("interval", getter=lambda: self._settings["interval"], setter=self._set_interval,
                           unit="s", vals=as_validator(INTERVALS), doc="Time per saved row; works while recording")

        self._connections: dict[str, Connection] = {}
        for entry in self._settings["instruments"]:
            self._connect_instrument(**entry)
        self._columns: dict[str, Column] = {}
        for entry in self._settings["columns"]:
            self._start_column(entry)
        self._thread = threading.Thread(target=self._keep_lockin, name="lock-in", daemon=True)
        self._thread.start()

    @classmethod
    def simulated(cls, name: str = "recorder", **options: Any) -> LockinRecorder:
        return cls(name, simulate=True, **options)

    def idn(self) -> dict[str, str | None]:
        return {"vendor": "levylabpitt", "model": "lockin-recorder", "serial": None, "firmware": VERSION}

    # -- recording and sweeps ----------------------------------------------

    def get_state(self) -> dict:
        """Lock-in, recording, sweep and instruments at a glance."""
        recorder = self._recorder
        return {"lockin": {"address": self._lockin_at()[0], **self._lockin,
                           "receiving": bool(recorder and recorder.receiving), **self._details,
                           "message_rate": recorder.message_rate if recorder else 0.0,
                           "missed": recorder.missed if recorder else 0},
                "simulated": self._sim is not None,
                "recording": self.recording,
                "path": str(recorder.path) if recorder and recorder.path else None,
                "since": recorder.started_at if recorder else None,
                "rows": recorder.rows_logged if recorder else 0,
                "samples_per_row": recorder.samples_per_row if recorder else 0,
                "saved_at": recorder.saved_at if recorder else None, "file_size": self._file_size(),
                "sweep": {**{k: v for k, v in self._sweep.items() if k != "began"},
                          "stopping": self._sweep["running"] and self._stop_sweep.is_set(),
                          "elapsed": time.monotonic() - self._sweep["began"] if self._sweep["running"] else None},
                "instruments": self.get_instruments()}

    def get_latest(self) -> dict:
        """The last row: every lock-in channel and column. None where there is no value."""
        with self._lock:
            row = self._rows[-1][1] if self._rows else {}
        return {k: _null(v) for k, v in row.items()}

    def start_recording(self) -> None:
        """Start the time log in the data folder."""
        recorder = self._connected()
        self._describe_file(recorder)
        recorder.start_log(self._folder())

    def stop_recording(self) -> None:
        """End the time log."""
        if self._recorder:
            self._recorder.stop_log()

    @limits(start=(-MAX_VOLTS, MAX_VOLTS), end=(-MAX_VOLTS, MAX_VOLTS))
    def sweep_output(self, channel: int, start: float, end: float, sweep_time: float, wait: float = 1.0,
                     pattern: str = "Ramp /") -> int:
        """Start a sweep of one output (volts, seconds), as :meth:`start_sweep`. ``wait`` is the time
        at the start value, for the filters to settle. The output stays at the end value."""
        return self.start_sweep({"sweepTime": sweep_time, "initialWaitTime": wait, "sweepChannels": [
            {"Channel": channel, "Start": start, "End": end, "Pattern": pattern}]})

    def start_sweep(self, config: dict | None = None) -> int:
        """Start a sweep in the format of the lock-in's set_sweep, or the one set in the window if no
        sweepChannels are given: None runs it as it is, {"sweepTime": 60} at another speed. Its file
        goes to <data folder>/Sweeps. It does not need a recording and does not disturb one. Returns
        its number; "sweep" in get_state has its progress and path."""
        config, folder = self._complete(config or {}), self._folder() / "Sweeps"
        number = self._begin_sweep(config, folder)
        self._change(sweep=config)
        return number

    def stop_sweep(self) -> None:
        """Stop the running sweep. What was swept is saved."""
        if not self._sweep["running"]:
            raise RecorderError("no sweep is running")
        self._stop_sweep.set()

    def set_sweep_config(self, config: dict) -> None:
        """Set the sweep in the window, as for start_sweep, without starting it."""
        self._change(sweep=self._complete(config))

    def get_sweep_config(self) -> dict:
        """The sweep set in the window, in the format of the lock-in's set_sweep."""
        return self._settings["sweep"]

    def start_lockin(self) -> None:
        """Start the lock-in's acquisition if it is idle."""
        lockin = self._connected().lockin
        if str(lockin.get_state()).lower() == "idle":
            lockin.set_state("start")
        self._lockin_now.set()

    def safe(self) -> None:
        """Stop a running sweep. A recording goes on: it moves nothing."""
        if self._sweep["running"]:
            self._stop_sweep.set()

    # -- settings and values -----------------------------------------------

    def configure(self, folder: str | None = None, name: str | None = None, comments: str | None = None,
                  interval: float | None = None, refresh: float | None = None, lockin: str | None = None,
                  stream_port: int | None = None, wiring: dict | None = None) -> dict:
        """Change the settings given. ``folder``: for the data; a relative one is inside Configure
        Experiment's device path. ``name``: of the files. ``comments``: stored with the next files.
        ``interval``: seconds per saved row. ``refresh``: seconds per row in the plots and get_latest.
        ``lockin``: its address. ``wiring``: any of current, plus, minus, excitation and reference, for
        conductance and resistance in the plots. Returns the settings."""
        new = {key: value for key, value in (("name", name), ("comments", comments), ("lockin", lockin),
                                             ("stream_port", stream_port)) if value is not None}
        moved = any(new.get(key, self._settings[key]) != self._settings[key] for key in ("lockin", "stream_port"))
        if self._sim and lockin is not None:
            raise RecorderError("this is the simulation: start the app without --sim for a real lock-in")
        if moved:
            self._not_busy("changing the lock-in")
            if "://" not in new.get("lockin", self._settings["lockin"]):
                raise RecorderError("the lock-in's address looks like tcp://localhost:29170")
        if folder is not None:
            new["folder"] = self._full_path(folder)
        if wiring is not None:
            new["wiring"] = self._rewired(wiring)
        for key, seconds in (("interval", interval), ("refresh", refresh)):
            if seconds is not None:
                if not INTERVALS[0] <= seconds <= INTERVALS[1]:
                    raise RecorderError(f"the time per row must be {INTERVALS[0]} s to a day")
                new[key] = float(seconds)
        self._change(**new)
        if self._recorder:
            self._recorder.interval = self._settings["interval"]
            self._recorder.live_interval = self._settings["refresh"]
        if moved:
            self._lockin_now.set()
        return self._settings

    def get_settings(self) -> dict:
        """The settings: those of configure, the sweep, the instruments and the columns."""
        return self._settings

    def set_values(self, values: dict) -> None:
        """Record values with the data: {"Insertion": 78, "Sample": "SA1"}. Numbers become columns;
        text and lists a file property."""
        recorder = self._connected()
        for name, value in values.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                recorder.set_value(name, value)
            else:
                recorder.notes[name] = value

    def clear_values(self) -> None:
        """Forget the values of set_values."""
        recorder = self._connected()
        for name in list(recorder.values):
            recorder.remove(name)
        recorder.notes.clear()

    # -- other instruments -------------------------------------------------

    def get_drivers(self) -> dict:
        """What add_instrument can connect, with default addresses."""
        return drivers()

    def get_instruments(self) -> list:
        """The instruments, whether each answers, and its last error."""
        return [c.describe() for c in list(self._connections.values())]

    def add_instrument(self, name: str, driver: str, address: str = "") -> None:
        """Connect to an instrument to record from. ``driver`` is one of get_drivers: a FLEX app
        such as "d-scan app", a FLEX driver, "any app" for any LevyLab app, or "FLEX station" for an instrument of a station, with an address like
        tcp://localhost:29500/ppms. An empty address is the driver's default. It connects in the
        background, and again whenever it is lost."""
        name = name.strip()
        if not name or name in self._connections:
            raise RecorderError(f"the instrument name {name!r} is " + ("already used" if name else "missing"))
        entry = {"name": name, "driver": driver, "address": address.strip()}
        self._connect_instrument(**entry)
        self._change(instruments=[*self._settings["instruments"], entry])

    def remove_instrument(self, name: str) -> None:
        """Disconnect an instrument. Its columns must be removed first."""
        used = [c["name"] for c in self._settings["columns"] if c["instrument"] == name]
        if used:
            raise RecorderError(f"{name} is used by {', '.join(used)}: remove that first")
        self._connection(name).close()
        del self._connections[name]
        self._change(instruments=[i for i in self._settings["instruments"] if i["name"] != name])

    @read
    def check_instruments(self) -> None:
        """Check every connection now. See get_instruments a moment later."""
        for connection in list(self._connections.values()):
            connection.check()
        self._lockin_now.set()

    def get_functions(self, instrument: str) -> list:
        """What an instrument can read, with arguments and help."""
        return self._connection(instrument).functions()

    def read_function(self, instrument: str, function: str, args: list | dict | None = None) -> dict:
        """Read one function of an instrument, to try it. Returns the reply and the values in it."""
        reply = self._connection(instrument).call(function, args)
        return {"reply": repr(reply), "values": values(reply)}

    def get_columns(self) -> list:
        """What is recorded from other instruments, with the last values and errors."""
        with self._lock:
            return [{**c, "value": _null(self._columns[c["name"]].current()), "error": self._columns[c["name"]].error}
                    for c in self._settings["columns"]]

    def add_columns(self, instrument: str, function: str, columns: list, args: list | dict | None = None,
                    every: float = 1.0) -> None:
        """Record values of one function, which is read once for all of them, every ``every`` seconds:
        columns = [{"name": "B", "field": "field", "unit": "Oe"}, {"name": "B status", "field": "status"}].
        ``field`` says which value of the reply, as in read_function's "values"; leave it out if there
        is one. True and false are recorded as 1 and 0."""
        every = max(float(every), 0.1)
        names = [str(c["name"]).strip() for c in columns]
        for name in names:
            if self._recorder:
                self._recorder.check_name(name)
            if not name or name in self._columns or names.count(name) > 1:
                raise RecorderError(f"the column name {name!r} is " + ("already used" if name else "missing"))
        reply = self._connection(instrument).call(function, args)
        entries = []
        for name, column in zip(names, columns, strict=True):
            field = column.get("field", "")
            entries.append({"name": name, "instrument": instrument, "function": function, "args": args,
                            "field": field, "unit": column.get("unit", ""), "every": every,
                            "text": isinstance(pick(reply, field, name), str)})
        with self._lock:
            for entry in entries:
                self._start_column(entry)
            self._change(columns=[*self._settings["columns"], *entries])

    def remove_column(self, name: str) -> None:
        """Stop recording a value of another instrument."""
        with self._lock:
            if name not in self._columns:
                raise RecorderError(f"no column {name!r}")
            self._columns.pop(name).stop()
            if self._recorder:
                self._recorder.remove(name)
            self._change(columns=[c for c in self._settings["columns"] if c["name"] != name])

    # -- for the window ----------------------------------------------------

    def quit(self) -> None:
        """For the window: close the recorder. Refused while it records or sweeps."""
        self._not_busy("closing")
        self.quitting = True

    @read
    def poll(self, id: int = 0, row: int = 0, event: int = 0, sweep: int = 0, point: int = 0) -> dict:
        """For the window: get_state, and what is new after the given row, event and sweep point."""
        self.polled_at = time.monotonic()
        if id != self._id:
            row = event = 0
        with self._lock:
            new = []
            for entry in reversed(self._rows):
                if entry[0] <= row:
                    break
                new.append(entry)
            new = new[::-1][:CHUNK]
            events = [e for e in self._events if e[0] > event]
        recorder = self._recorder
        if sweep != self._sweep["number"]:
            point = 0
        fresh = (recorder.sweep_points if recorder else [])[point:]
        return {"id": self._id, "held": self.held_by() or "", "state": self.get_state(), "settings": self._settings,
                "default_name": self._default_name(), "columns": self.get_columns(),
                "values": {**recorder.values, **recorder.notes} if recorder else {},
                "row": new[-1][0] if new else row, "rows": [r for _, r in new],
                "event": events[-1][0] if events else event, "events": [text for _, text in events],
                "point": point + len(fresh), "points_from": point,
                "points": {name: np.concatenate([p[name] for p in fresh if name in p]).tolist()
                           for name in (fresh[0] if fresh else ())}}

    # -- internals ---------------------------------------------------------

    @local
    def close(self) -> None:
        if self._stopping.is_set():
            return
        if self._sweep_thread is not None:  # saves what was swept
            self._stop_sweep.set()
            self._sweep_thread.join(15)
        self._stopping.set()
        self._lockin_now.set()
        for connection in self._connections.values():
            connection.close()
        for column in self._columns.values():
            column.stop()
        self._thread.join(10)
        try:
            if self._recorder:
                self._recorder.stop()
                self._recorder.lockin.close()
        finally:
            if self._sim:
                self._sim.stop()

    @property
    def recording(self) -> bool:
        return bool(self._recorder and self._recorder.recording)

    @property
    def busy(self) -> bool:
        return self._sweep["running"] or self.recording

    def _not_busy(self, what: str) -> None:
        if self._sweep["running"]:
            raise RecorderError(f"wait for the sweep to finish before {what}")
        if self.busy:
            raise RecorderError(f"stop recording before {what}")

    def _connected(self) -> Recorder:
        if self._recorder is None:
            error = self._lockin["error"]
            raise RecorderError("the lock-in is not connected" + (f": {error}" if error else ""))
        return self._recorder

    def _connection(self, name: str) -> Connection:
        if name not in self._connections:
            raise RecorderError(f"no instrument {name!r}")
        return self._connections[name]

    def _lockin_at(self) -> tuple[str, int]:
        if self._sim:
            return self._sim.address, self._sim.port
        return self._settings["lockin"], self._settings["stream_port"]

    def _set_interval(self, seconds: float) -> None:
        self.configure(interval=seconds)

    def _folder(self) -> Path:
        if not self._settings["folder"]:
            raise RecorderError("choose a data folder first")
        return Path(self._settings["folder"])

    def _full_path(self, folder: str) -> str:
        path = Path(folder)
        if folder and not path.is_absolute():
            base = self._control_experiment.get("Experiment", {}).get("Device Path")
            if not base:
                raise RecorderError("give the full path of the folder")
            path = Path(base) / path
        return str(path) if folder else ""

    def _default_name(self) -> str:
        return metadata.device_name(self._control_experiment) or "lockin"

    def _file_size(self) -> int:
        try:
            return self._recorder.path.stat().st_size
        except (AttributeError, OSError):  # nothing saved yet
            return 0

    def _rewired(self, changes: dict) -> dict:
        new = wiring.checked({**self._settings["wiring"], **changes})
        if new != self._settings["wiring"] and self._recorder:
            self._recorder.note(f"device wiring: {json.dumps(new)}")
        return new

    def _describe_file(self, recorder: Recorder) -> None:
        """What the next file is called, and what is stored with it."""
        if not recorder.recording:
            recorder.name = self._settings["name"] or self._default_name()
            recorder.comments = self._settings["comments"]
        wired = self._settings["wiring"]
        recorder.properties = {"<Wiring>": json.dumps(wiring.with_excitation(wired, self._details))} \
            if wiring.quantities(wired) else {}

    def _complete(self, config: dict) -> dict:
        config = _checked(config if "sweepChannels" in config else {**self._settings["sweep"], **config})
        for allowed in _station_limits(self._lockin_at()[0]):
            for channel in config["sweepChannels"]:
                for volts in (channel["Start"], channel["End"], *channel["Table"]):
                    try:
                        allowed.validate(volts)
                    except ValueError as e:
                        raise RecorderError(f"AO{channel['Channel']}: {e}, the lock-in's limit in flex.toml") from None
        return config

    def _begin_sweep(self, config: dict, folder: Path) -> int:
        recorder = self._connected()
        if self._sweep["running"]:
            raise RecorderError("a sweep is already running")
        self._describe_file(recorder)
        recorder.sweep_points = []
        self._sweep = {"number": self._sweep["number"] + 1, "running": True, "config": config, "path": None,
                       "error": None, "stopped": False, "began": time.monotonic()}
        self._stop_sweep = threading.Event()
        self._sweep_thread = threading.Thread(target=self._run_sweep, name="sweep",
                                              args=(recorder, config, folder, self._stop_sweep))
        self._sweep_thread.start()
        return self._sweep["number"]

    def _run_sweep(self, recorder: Recorder, config: dict, folder: Path, stop: threading.Event) -> None:
        path = error = None
        stopped = False
        try:
            sweep = recorder.run_sweep(config, folder=folder, stop=stop)
            path, stopped = str(sweep.path), sweep.stopped
        except Exception as e:
            log.exception("Sweep failed")
            error = str(e) or repr(e)
        self._sweep = {**self._sweep, "running": False, "path": path, "error": error, "stopped": stopped}

    def _connect_instrument(self, name: str, driver: str, address: str) -> None:
        self._connections[name] = Connection(name, driver, address, self._note)

    def _start_column(self, entry: dict) -> None:
        instrument, function, args = entry["instrument"], entry["function"], entry["args"]
        reading = self._readings.setdefault(
            json.dumps([instrument, function, args]),
            Reading(lambda: self._connection(instrument).call(function, args)))

        def value() -> float | str:
            return pick(reading.get(entry["every"] / 2), entry["field"], entry["name"])

        column = Column(entry["name"], value, entry["every"], lambda text, level=0: self._note(text),
                        text=entry["text"])
        self._columns[entry["name"]] = column
        column.start()
        if self._recorder:
            self._recorder.attach(column)

    def _keep_lockin(self) -> None:
        """Connect to the lock-in, watch its state, and connect again when its address changes."""
        connected_to, details_at = None, 0.0
        while not self._stopping.is_set():
            self._lockin_now.clear()
            wanted = self._lockin_at()
            try:
                if self._recorder and connected_to != wanted:
                    with self._lock:
                        old, self._recorder = self._recorder, None
                    old.stop()
                    old.lockin.close()
                if self._recorder is None:
                    self._open_lockin(*wanted)
                    connected_to, details_at = wanted, 0.0
                lockin = self._recorder.lockin
                self._lockin = {"connected": True, "state": str(lockin.get_state()).lower(),
                                "version": (lockin.metadata.get("idn") or {}).get("firmware"),
                                "fs_out": lockin.get_fs_out(), "error": ""}
                if time.monotonic() - details_at > DETAILS_EVERY:
                    self._details, details_at = _details(lockin), time.monotonic()
            except Exception as e:
                error = explain(e, wanted[0])
                if self._lockin["connected"]:
                    self._note(f"the lock-in: {error}")
                self._lockin = {**self._lockin, "connected": False, "error": error}
            self._lockin_now.wait(LOCKIN_CHECK)

    def _open_lockin(self, address: str, stream_port: int) -> None:
        lockin = Lockin("lockin", address)
        try:
            try:
                lockin.get_stream_info()
            except Exception as e:
                raise RecorderError("it has no live stream: version 3.11 or later is needed") from e
            recorder = Recorder(lockin, interval=self._settings["interval"],
                                live_interval=self._settings["refresh"], stream_port=stream_port)
            recorder.on_row, recorder.on_event = self._add_row, self._add_event
            recorder.start()
        except Exception:
            lockin.close()
            raise
        with self._lock:
            for column in self._columns.values():
                recorder.attach(column)
            self._recorder = recorder
        self._note(f"connected to the lock-in at {address}")

    def _note(self, text: str) -> None:
        """Show an event, and store it with the data while recording."""
        if self._recorder:
            self._recorder.note(text)
        else:
            log.info(text)
            self._add_event(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {text}")

    def _add_row(self, row: dict[str, float | str]) -> None:
        with self._lock:
            self._row_count += 1
            self._rows.append((self._row_count, row))
            if len(self._rows) > MAX_ROWS:
                self._rows = self._rows[:-1:2] + self._rows[-1:]

    def _add_event(self, text: str) -> None:
        with self._lock:
            self._event_count += 1
            self._events.append((self._event_count, text))

    def _change(self, **settings: Any) -> None:
        self._settings = {**self._settings, **settings}
        if self._file is None:
            return
        self._file.parent.mkdir(parents=True, exist_ok=True)
        new = self._file.with_suffix(".new")
        new.write_text(json.dumps(self._settings, indent=2), encoding="utf-8")
        new.replace(self._file)

    def _read_settings(self) -> dict:
        try:
            return json.loads(self._file.read_text(encoding="utf-8")) if self._file else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            log.exception("Could not read %s, using the defaults", self._file)
            return {}


def _checked(config: dict) -> dict:
    """A sweep in the lock-in's format, complete and within the output range."""
    try:
        channels = [{"Enable?": True, "Channel": int(c["Channel"]), "Start": float(c["Start"]), "End": float(c["End"]),
                     "Pattern": c.get("Pattern", "Ramp /"), "Table": c.get("Table") or []}
                    for c in config["sweepChannels"] if c.get("Enable?", True)]
        checked = {"sweepTime": float(config["sweepTime"]), "initialWaitTime": float(config.get("initialWaitTime", 1)),
                   "returnToStart": bool(config.get("returnToStart", False)), "sweepChannels": channels}
    except (KeyError, TypeError, ValueError) as e:
        raise RecorderError(f"the sweep is not complete: {e!r}") from e
    if not channels:
        raise RecorderError("the sweep has no output")
    for c in channels:
        if c["Pattern"] not in PATTERNS:
            raise RecorderError(f"unknown pattern {c['Pattern']!r}, choose one of: {', '.join(PATTERNS)}")
        if c["Pattern"] == "Table" and len(c["Table"]) < 2:
            raise RecorderError(f"the table of AO{c['Channel']} needs at least 2 values")
    if len({c["Channel"] for c in channels}) < len(channels):
        raise RecorderError("an output is in the sweep twice")
    if not (checked["sweepTime"] > 0 and checked["initialWaitTime"] >= 0):
        raise RecorderError("the sweep time must be more than 0 s")
    if any(not abs(v) <= MAX_VOLTS for c in channels for v in (c["Start"], c["End"], *c["Table"])):
        raise RecorderError(f"the sweep goes beyond {MAX_VOLTS:g} V")
    return checked


def _station_limits(address: str) -> list:
    """What this PC's flex.toml allows for the DC outputs of the lock-in at ``address``."""
    port = urlsplit(address).port
    return [as_validator(spec.limits[key]) for spec in load_config().instruments.values()
            if spec.driver == "levylab.lockin" and urlsplit(spec.address or DEFAULTS["lockin"]).port == port
            for key in ("set_ao_dc.value", "set_ao.value") if key in spec.limits]


def _details(lockin: Lockin) -> dict:
    """The lock-in's settings that matter for the data."""
    sampling = lockin.get_sampling()
    return {"fs": sampling["Fs"], "samples": sampling["#s"],
            "references": [{"number": r["Channel"], "frequency": r["Frequency"], "phase": r["Phase"], "tc": r["TC"],
                            "order": r["Roll-Off"]} for r in lockin.get_ref_configs() if r.get("Enable?", True)],
            "outputs": [{"number": o["Channel"], "amplitude": o["Amplitude"], "offset": o["Offset"],
                         "frequency": o["Frequency"], "function": o["Function"]}
                        for o in lockin.get_ao_configs() if o.get("Enable?", True)]}


def _null(value: float | str) -> float | str | None:
    """None for NaN and for no text."""
    return None if value != value or value == "" else value
