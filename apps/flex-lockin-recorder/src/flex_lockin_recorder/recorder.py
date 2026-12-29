"""Lock-in vs time from the lock-in's live stream, with sweeps taken while it records."""

from __future__ import annotations

import json
import logging
import queue
import re
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby
from pathlib import Path
from time import monotonic, sleep
from time import time as unix_time

import numpy as np

from flex_drivers.levylab.lockin_stream import STREAM_PORT, StreamMessage, state_name
from flex_lockin_recorder import metadata
from flex_lockin_recorder.connections import pick
from flex_lockin_recorder.tdms import DataFile

LABVIEW_EPOCH = 2082844800.0  # seconds from 1904-01-01 to 1970-01-01
SAVE_EVERY = 5.0  # s
SILENCE = 5.0  # s without results before it counts as a gap
SWEEP_TOPICS = ("sweep.ao", "sweep.ai", "sweep.x", "sweep.y")

_RESULT = re.compile(r"(AO|AI)(\d+)\.Mean|AI(\d+)\.Ref(\d+)\.([XY])")
_RESERVED = re.compile(r"Time|Time-Array|(AO|AI|X|Y)\d+.*")
log = logging.getLogger("flex_lockin_recorder")


class SweepError(RuntimeError):
    """A sweep that could not be run, read or saved. ``sweep`` has the data if only saving failed."""

    sweep: Sweep | None = None


@dataclass
class Sweep:
    path: Path | None
    data: dict[str, np.ndarray]
    stopped: bool = False  # before its end

    def __getitem__(self, name: str) -> np.ndarray:
        return self.data[name]


class Averager:
    """Turns the samples of the results messages into one mean per interval of the lock-in's time."""

    def __init__(self, interval: float):
        self.interval = interval
        self._messages: list[tuple[float, dict[str, np.ndarray]]] = []
        self._start: float | None = None

    def add(self, t0: float, columns: dict[str, np.ndarray]) -> tuple[float, dict[str, np.ndarray]] | None:
        """Add a message. Returns what ``take`` does if it begins a new interval."""
        done = None
        if self._start is None:
            self._start = t0
        elif not 0 <= t0 - self._start < self.interval:
            done = self.take()
            if t0 > self._start:
                self._start += (t0 - self._start) // self.interval * self.interval
            else:
                self._start = t0
        self._messages.append((t0, columns))
        return done

    def take(self) -> tuple[float, dict[str, np.ndarray]] | None:
        """The mean time and all samples since the last time, or None if there are none."""
        if not self._messages:
            return None
        samples: dict[str, list[np.ndarray]] = {}
        for _, columns in self._messages:
            for name, values in columns.items():
                samples.setdefault(name, []).append(values)
        time = float(np.mean([t for t, _ in self._messages]))
        self._messages = []
        return time, {name: np.concatenate(samples[name]) for name in sorted(samples, key=_column_order)}

    def end(self) -> tuple[float, dict[str, np.ndarray]] | None:
        """``take``, and begin afresh with the next message."""
        done = self.take()
        self._start = None
        return done


class Recorder:
    """Writes one row per ``interval`` to a TDMS file for as long as it runs.

        with Recorder(lockin, folder, interval=1.0) as rec:
            rec.add_column("Temperature", ppms.get_temperature)
            iv = rec.sweep(channel=1, start=-0.1, end=0.1, time=30)

    A row is the mean of every lock-in sample in its interval. Sweeps go to their own files.
    A change in the columns continues the time log in the next numbered file.

    Without a ``folder`` it only watches the lock-in; ``start_log`` and ``stop_log`` start and end
    the recording.

    Args:
        lockin: a FLEX ``Lockin`` (3.11+).
        folder: where the time log goes; sweeps go to ``sweep_folder`` (``<folder>/Sweeps``).
        name: file name before the number; by default the Control Experiment device.
        interval: seconds per row. It can be changed while recording.
        live_interval: seconds per row of ``latest`` and ``on_row``; by default the same.
        scatter: also save the standard deviation of X and Y in each row (``X1_std``).
    """

    def __init__(self, lockin, folder: str | Path | None = None, *, name: str | None = None, interval: float = 1.0,
                 live_interval: float | None = None, comments: str = "", scatter: bool = False,
                 sweep_folder: str | Path | None = None, stream_port: int = STREAM_PORT):
        if interval <= 0 or (live_interval is not None and live_interval <= 0):
            raise ValueError("interval must be more than 0 s")
        self.lockin = lockin
        self.folder = Path(folder) if folder else None
        self._sweep_folder = Path(sweep_folder) if sweep_folder else None
        self._logged, self._live = Averager(interval), Averager(live_interval or interval)
        self._live_follows = live_interval is None
        self.comments = comments
        self.scatter = scatter
        self.latest: dict[str, float | str] = {}
        #: called with each row and with each event's text, from the recorder's threads
        self.on_row: Callable[[dict[str, float | str]], None] | None = None
        self.on_event: Callable[[str], None] | None = None
        #: the results since the running (or last) sweep began to ramp, by column name
        self.sweep_points: list[dict[str, np.ndarray]] = []
        self._sweep_times: list[float] = []  # of those
        self.recording = False
        self.rows_logged = 0
        self.samples_per_row = 0  # averaged in the last saved row
        self.missed = 0  # messages, since the start
        self.saved_at: float | None = None  # Unix time
        self._arrivals: deque[float] = deque(maxlen=100)
        self.started_at: float | None = None  # of the recording, Unix time
        #: text and lists to store with the data, beside the columns
        self.notes: dict[str, object] = {}
        self.properties: dict[str, str] = {}  # more to store with each file
        self._settings = metadata.control_experiment()
        self.name = name or metadata.device_name(self._settings) or "lockin"
        self._stream_port = stream_port

        self._values: dict[str, float] = {}
        self._columns: dict[str, Column] = {}
        self._lock = threading.Lock()  # for the two above
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None

        self._writing = threading.RLock()  # for everything below
        self._rows: list[dict[str, float | str]] = []
        self._file: DataFile | None = None
        self._file_columns: tuple[str, ...] = ()
        self._saved_at = 0.0
        self._save_failed = False
        self._missed = 0
        self._results_at = 0.0
        self._silent = False
        self._ramping = False

        self._last_t0: float | None = None
        self._events: deque[str] = deque()
        self._event_count = 0
        self._sweeping = threading.Lock()
        self._inbox: queue.Queue[StreamMessage] | None = None

    # -- columns -----------------------------------------------------------

    def add_column(self, name: str, read: Callable[[], object], field: str | None = None,
                   every: float | None = None) -> None:
        """Record ``read()`` as a column, read every ``every`` seconds (at least 1 by default).

        ``read`` may return a number, or a dictionary: then ``field`` says which value, unless it has
        only one number or one called like the column (``temperature`` for ``Temperature``). True and
        false are recorded as 1 and 0, and text as text.

        It is read on its own thread, so a slow instrument does not hold up the lock-in data.
        LevyLab instruments can be used in your script meanwhile; one on a serial or VISA line
        needs a lock around its calls.
        """
        self.check_name(name)
        first = pick(read(), field, name)
        column = Column(name, lambda: pick(read(), field, name), every or max(self.interval, 1.0),
                        self.note, self._stopping, text=isinstance(first, str))
        column.keep(first)
        self.attach(column)
        if self._thread is not None:
            column.start()

    def attach(self, column: Column) -> None:
        """Record a column that is read elsewhere."""
        with self._lock:
            self._columns[column.name] = column

    def remove(self, name: str) -> None:
        """Stop recording a column or a value."""
        with self._lock:
            self._columns.pop(name, None)
            self._values.pop(name, None)

    def set_value(self, name: str, value: float) -> None:
        """Record a value your script controls (e.g. a stage position) from now on."""
        known = name in self.values
        if not known:
            self.check_name(name)
        with self._lock:
            self._values[name] = float(value)

    def check_name(self, name: str) -> None:
        with self._lock:
            taken = name in self._columns or name in self._values
        if taken or _RESERVED.fullmatch(name):
            raise ValueError(f"the column name {name!r} is already used")

    @property
    def values(self) -> dict[str, float]:
        """What set_value has set."""
        with self._lock:
            return dict(self._values)

    # -- rates -------------------------------------------------------------

    @property
    def interval(self) -> float:
        """Seconds per row."""
        return self._logged.interval

    @interval.setter
    def interval(self, seconds: float) -> None:
        if seconds <= 0:
            raise ValueError("interval must be more than 0 s")
        if self.recording and seconds != self._logged.interval:
            self.note(f"one row per {seconds:g} s from now on")
        self._logged.interval = seconds
        if self._live_follows:
            self._live.interval = seconds

    @property
    def live_interval(self) -> float:
        """Seconds per row of ``latest`` and ``on_row``."""
        return self._live.interval

    @live_interval.setter
    def live_interval(self, seconds: float) -> None:
        self._live_follows, self._live.interval = False, seconds

    @property
    def message_rate(self) -> float:
        """Results messages per second, lately."""
        arrivals = list(self._arrivals)
        if len(arrivals) < 2 or not self.receiving:
            return 0.0
        return (len(arrivals) - 1) / (arrivals[-1] - arrivals[0])

    # -- start and stop ----------------------------------------------------

    @property
    def path(self) -> Path | None:
        """The time log being written, or the last one."""
        return self._file.path if self._file else None

    @property
    def sweep_folder(self) -> Path | None:
        return self._sweep_folder or (self.folder / "Sweeps" if self.folder else None)

    @property
    def receiving(self) -> bool:
        return self._last_t0 is not None and not self._silent

    def start(self) -> None:
        """Watch the lock-in and, with a folder, record."""
        if self._thread is not None:
            raise RuntimeError("a Recorder can only be started once")
        if self.folder:
            self.start_log()
        if _state(self.lockin) == "idle":
            self.note("the lock-in is idle: there is no data until it runs", logging.WARNING)
        self._stream = self.lockin.stream("results", "state", "sweep", port=self._stream_port)
        self._results_at = self._saved_at = monotonic()
        self._thread = threading.Thread(target=self._run, name="lockin-recorder", daemon=True)
        self._thread.start()
        for column in list(self._columns.values()):
            column.start()

    def start_log(self, folder: str | Path | None = None) -> None:
        """Start a recording in the next numbered file of ``folder``."""
        with self._writing:
            if self.recording:
                raise RuntimeError("already recording")
            if self._rows:
                raise RuntimeError(f"{len(self._rows)} rows of the last recording are not saved yet")
            self.folder = Path(folder) if folder else self.folder
            if self.folder is None:
                raise ValueError("choose a folder for the data")
            self.folder.mkdir(parents=True, exist_ok=True)
            self._logged.end()
            self._file, self._file_columns = None, ()
            self._events.clear()
            self._event_count = self.rows_logged = self.samples_per_row = 0
            self.saved_at = None
            self.started_at = unix_time()
            self.recording = True

    def stop_log(self) -> None:
        """Save what is left and end the recording. If saving fails, call it again."""
        with self._writing:
            self._log_row(self._logged.end())
            self.recording = False
        for _ in range(5):
            with self._writing:
                self._save()
                if not self._rows:
                    return
            sleep(1)
        raise OSError(f"the last {len(self._rows)} rows could not be saved to {self.folder}")

    def stop(self) -> None:
        """End the recording and stop. The lock-in keeps running. If saving fails, call it again."""
        if self._thread is None:
            return
        if self.recording or self._rows:
            self.stop_log()
        if not self._stopping.is_set():
            self._stopping.set()
            self._thread.join()
            self._stream.close()

    def __enter__(self) -> Recorder:
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    # -- recording thread --------------------------------------------------

    def _run(self) -> None:
        last_error = None
        while not self._stopping.is_set():
            try:
                message = self._stream.receive(0.2)
                with self._writing:
                    if message is not None:
                        self._handle(message)
                    self._check_silence()
                    if monotonic() - self._saved_at >= SAVE_EVERY:
                        self._save()
            except Exception as e:
                if repr(e) != last_error:
                    log.exception("Error while recording; it goes on")
                    self.note(f"error: {e!r}", logging.ERROR)
                last_error = repr(e)
                self._stopping.wait(0.1)

    def _handle(self, message: StreamMessage) -> None:
        if message.topic == "results":
            self._missed += message.missed
            self.missed += message.missed
            self._add_results(message)
            return
        if message.topic == "state":
            ramping = state_name(message) == "sweeping"
            if ramping and not self._ramping:
                self.sweep_points, self._sweep_times = [], []
            self._ramping = ramping
        if (inbox := self._inbox) is not None:
            inbox.put(message)

    def _add_results(self, message: StreamMessage) -> None:
        if self._silent:
            self.note(f"data again after {monotonic() - self._results_at:.1f} s")
            self._silent = False
        self._results_at = monotonic()
        t0 = message.t0 if message.t0 is not None else message.received_at
        self._last_t0 = t0
        self._arrivals.append(self._results_at)
        columns = _result_columns(message)
        if self.recording:
            self._log_row(self._logged.add(t0, columns))
        self._show_row(self._live.add(t0, columns))
        if self._ramping:
            self.sweep_points.append(columns)
            self._sweep_times.append(t0)

    def _row(self, time: float, samples: dict[str, np.ndarray]) -> dict[str, float | str]:
        with self._lock:
            row = dict(self._values)
            columns = list(self._columns.values())
        row["Time"] = time + LABVIEW_EPOCH
        row.update((c.name, c.current()) for c in columns)
        row.update((name, float(v.mean())) for name, v in samples.items())
        if self.scatter:
            row.update((f"{name}_std", float(v.std())) for name, v in samples.items() if name[0] in "XY")
        return row

    def _log_row(self, done: tuple[float, dict[str, np.ndarray]] | None) -> None:
        if done:
            self._rows.append(self._row(*done))
            self.rows_logged += 1
            self.samples_per_row = max((v.size for v in done[1].values()), default=0)

    def _show_row(self, done: tuple[float, dict[str, np.ndarray]] | None) -> None:
        if done:
            self.latest = self._row(*done)
            if self.on_row:
                self.on_row(self.latest)

    def _check_silence(self) -> None:
        if not self._silent and monotonic() - self._results_at > SILENCE:
            self._silent = True
            self._arrivals.clear()
            if self.recording:
                self._log_row(self._logged.end())
            self._show_row(self._live.end())
            self.note("no data from the lock-in", logging.WARNING)

    def _save(self) -> None:
        """Write the waiting rows. If that fails they are kept for the next time."""
        self._saved_at = monotonic()
        if self._missed:
            self.note(f"{self._missed} results messages were missed", logging.WARNING)
            self._missed = 0
        try:
            for columns, group in groupby(list(self._rows), key=tuple):
                rows = list(group)
                if self._file is None or columns != self._file_columns:
                    self._file, self._file_columns = self._new_file(self.folder), columns
                self._append(self._file, {c: np.array([row[c] for row in rows]) for c in columns})
                self.saved_at = unix_time()
                del self._rows[:len(rows)]
            if self._events and self._file is not None:
                self._append(self._file, {})
        except OSError as e:
            if not self._save_failed:
                self._save_failed = True
                self.note(f"could not save, retrying: {e}", logging.ERROR)
            return
        if self._save_failed:
            self._save_failed = False
            self.note("saving works again")

    def _append(self, file: DataFile, channels: dict[str, np.ndarray]) -> None:
        events = list(self._events)
        first = self._event_count + 1
        file.append(channels, {f"Event.{i:06d}": text for i, text in enumerate(events, first)})
        self._event_count += len(events)
        for _ in events:
            self._events.popleft()

    def _new_file(self, folder: Path, properties: dict[str, str] | None = None) -> DataFile:
        return DataFile(folder, self.name, {
            **metadata.file_properties(self.lockin, self._settings, self.comments), **self.properties,
            **(properties or {}),
            "<LockinRecorder>": json.dumps({"interval": self.interval,
                                            "lockin": self.lockin.metadata.get("idn")}, default=str),
            **({"<ExptParams>": json.dumps(self.notes, default=str)} if self.notes else {})})

    def note(self, text: str, level: int = logging.INFO) -> None:
        """Log an event, and store it in the time log. Called from any thread."""
        log.log(level, text)
        event = f"{datetime.now().astimezone().isoformat(timespec='milliseconds')} {text}"
        if self.recording:
            self._events.append(event)
        if self.on_event:
            self.on_event(event)

    # -- sweeps ------------------------------------------------------------

    def sweep(self, channel: int, start: float, end: float, time: float, *, wait: float = 1.0,
              pattern: str = "Ramp /", return_to_start: bool = False) -> Sweep:
        """Sweep the DC offset of one AO channel in volts, and wait for the data."""
        return self.run_sweep({"sweepTime": time, "initialWaitTime": wait, "returnToStart": return_to_start,
                               "sweepChannels": [{"Enable?": True, "Channel": channel, "Start": start,
                                                  "End": end, "Pattern": pattern, "Table": []}]})

    def run_sweep(self, config: dict, timeout: float = 30.0, folder: str | Path | None = None,
                  stop: threading.Event | None = None) -> Sweep:
        """Run a sweep given in the format of ``Lockin.set_sweep`` (for several channels).

        Setting ``stop`` from another thread stops it; what was swept is saved. The event is cleared
        if the lock-in could not be told.
        """
        stop = stop or threading.Event()
        folder = folder or self.sweep_folder
        if folder is None:
            raise ValueError("choose a folder for the data")
        if self._thread is None or self._stopping.is_set():
            raise RuntimeError("start the recorder before a sweep")
        if not self._sweeping.acquire(blocking=False):
            raise SweepError("another sweep is running")
        try:
            since = self._prepare_sweep()
            self._inbox = queue.Queue()
            self.lockin.set_sweep(config)
            sleep(0.5)  # as Lockin.lockin_sweep does
            if stop.is_set():
                raise SweepError("it was stopped before it began")
            self.lockin.set_state("start sweep")
            self.note(f"sweep started: {_describe(config)}")
            duration = config["initialWaitTime"] + config["sweepTime"] * (2 if config.get("returnToStart") else 1)
            data = self._receive_sweep(self._inbox, since, duration + timeout, stop)
            if data is None and stop.is_set():
                data = self._live_sweep()
            elif data is None:
                self.note("the sweep data did not arrive on the stream; reading it from the lock-in",
                           logging.WARNING)
                data = self._read_sweep(since)
            return self._save_sweep(config, data, Path(folder), stop.is_set())
        except SweepError as e:
            self.note(f"sweep failed: {e}", logging.ERROR)
            raise
        finally:
            self._inbox = None
            self._sweeping.release()

    def _prepare_sweep(self) -> float:
        """Make sure the lock-in runs and the stream works. Returns the lock-in's time."""
        state = _state(self.lockin)
        if state == "sweeping":
            raise SweepError("the lock-in is already sweeping")
        if state == "idle":
            self.note("starting the lock-in for a sweep")
            self.lockin.set_state("start")
        asked = monotonic()
        while self._results_at < asked or self._last_t0 is None:
            if monotonic() - asked > 10:
                raise SweepError("no data on the lock-in's stream")
            sleep(0.05)
        return self._last_t0

    def _receive_sweep(self, inbox: queue.Queue, since: float, timeout: float,
                       stop: threading.Event) -> dict[str, np.ndarray] | None:
        got: dict[str, StreamMessage] = {}
        deadline = monotonic() + timeout
        swept = told = False
        while len(got) < len(SWEEP_TOPICS) and monotonic() < deadline:
            if stop.is_set() and not told:
                try:
                    self.lockin.set_state("stop sweep")
                except Exception as e:
                    stop.clear()
                    self.note(f"the sweep could not be stopped: {e}", logging.ERROR)
                else:
                    told = True
                    deadline = min(deadline, monotonic() + 5)
                    self.note("sweep stopped")
            try:
                message = inbox.get(timeout=0.2)
            except queue.Empty:
                continue
            if message.topic == "state":
                if state_name(message) == "sweeping":
                    swept = True
                elif swept:  # over: the data follows at once, or not at all
                    deadline = min(deadline, monotonic() + 5)
            elif message.t0 is None or message.t0 >= since - 1:
                got[message.topic] = message
                if {"sweep.ao", "sweep.ai"} <= got.keys():  # X and Y need a reference
                    deadline = min(deadline, monotonic() + 2)
        if not {"sweep.ao", "sweep.ai"} <= got.keys():
            return None
        data = {"Time-Array": got["sweep.ai"].times() + LABVIEW_EPOCH}
        for topic in SWEEP_TOPICS:
            if topic in got:
                kind = topic.split(".")[1].upper()
                for entry, values in zip(got[topic].channels, got[topic].data, strict=False):
                    data[_column_name(kind, entry["ao" if kind == "AO" else "ai"], entry.get("ref", 1))] = np.array(values)
        return data

    def _live_sweep(self) -> dict[str, np.ndarray]:
        """The part of a stopped sweep that was seen live, for if the lock-in does not send it."""
        with self._writing:
            points, times = list(self.sweep_points), list(self._sweep_times)
        if len(points) < 2:
            raise SweepError("it was stopped before there was data")
        names = sorted(set.intersection(*(set(p) for p in points)), key=_column_order)
        sizes = [p[names[0]].size for p in points]
        lengths = np.append(np.diff(times), np.median(np.diff(times)))
        data = {"Time-Array": np.concatenate([t + length * np.arange(n) / n for t, length, n
                                              in zip(times, lengths, sizes, strict=False)]) + LABVIEW_EPOCH}
        data.update((name, np.concatenate([p[name] for p in points])) for name in names)
        return data

    def _read_sweep(self, since: float) -> dict[str, np.ndarray]:
        """The last sweep over the command port, if it is the one just run."""
        try:
            groups = self.lockin.get_sweep_waveforms()
            first = groups["AI"][0]
            t0 = StreamMessage("sweep.ai", {"t0": first["t0"]}, None).t0
            if t0 is None:
                raise SweepError(f"cannot tell if the lock-in's sweep data is new (its time is {first['t0']!r})")
            if t0 < since - 1:
                raise SweepError("the lock-in has no data for this sweep")
            data = {"Time-Array": t0 + first["dt"] * np.arange(len(first["Y"])) + LABVIEW_EPOCH}
            for kind in ("AO", "AI", "X", "Y"):
                waveforms = groups.get(kind, [])
                if kind in "XY" and len(waveforms) > len(groups["AI"]):
                    raise SweepError("the lock-in's sweep data does not say which reference X and Y belong to")
                for i, waveform in enumerate(waveforms, 1):
                    data[_column_name(kind, i)] = np.array(waveform["Y"], dtype=float)
            return data
        except SweepError:
            raise
        except Exception as e:
            raise SweepError(f"the sweep data could not be read: {e!r}") from e

    def _save_sweep(self, config: dict, arrays: dict[str, np.ndarray], folder: Path,
                    stopped: bool = False) -> Sweep:
        with self._lock:
            values, columns = dict(self._values), list(self._columns.values())
        data = {name: np.array([value]) for name, value in values.items()}
        data["Time"] = np.array([unix_time() + LABVIEW_EPOCH])
        data.update((c.name, np.array([c.current()])) for c in columns)
        data.update(arrays)
        file = self._new_file(folder, {"<LockinSweep>": json.dumps(config), "Sweep-Data-Valid": "TRUE",
                                       **({"Sweep-Stopped": "TRUE"} if stopped else {})})
        for attempt in range(5):
            try:
                file.append(data)
                break
            except OSError as e:
                if attempt == 4:
                    error = SweepError(f"the sweep could not be saved to {folder}: {e}")
                    error.sweep = Sweep(None, data, stopped)
                    raise error from e
                sleep(1)
        self.note(f"sweep saved: {file.path.parent.name}/{file.path.name}")
        return Sweep(file.path, data, stopped)


class Column:
    """A value read from an instrument on its own thread."""

    def __init__(self, name: str, read: Callable[[], float | str], every: float,
                 note: Callable[..., None], stopping: threading.Event | None = None, text: bool = False):
        self.name = name
        self.text = text
        self.error = ""
        self._read, self._every, self.note = read, every, note
        self._stopping = stopping or threading.Event()
        self._latest: tuple[float | str | None, float] = (None, 0.0)

    def read(self) -> float | str:
        return self.keep(self._read())

    def keep(self, value: float | str) -> float | str:
        value = str(value) if self.text else float(value)
        self._latest = (value, monotonic())
        return value

    def start(self) -> None:
        threading.Thread(target=self._run, name=f"column {self.name}", daemon=True).start()

    def stop(self) -> None:
        self._stopping.set()

    def current(self) -> float | str:
        """The last value. NaN, or "" for text, if there is none or it is old."""
        value, read_at = self._latest
        if value is None or monotonic() - read_at > max(10.0, 5 * self._every):
            return "" if self.text else float("nan")
        return value

    def _run(self) -> None:
        while not self._stopping.wait(self._every):
            try:
                self.read()
            except Exception as e:
                if not self.error:
                    self.note(f"{self.name} could not be read: {e}", logging.WARNING)
                self.error = str(e) or repr(e)
            else:
                if self.error:
                    self.note(f"{self.name} is read again")
                self.error = ""


def _describe(config: dict) -> str:
    def ramp(c: dict) -> str:
        pattern = c.get("Pattern", "Ramp /")
        values = f"table of {len(c['Table'])}" if pattern == "Table" else f"{c['Start']:g} to {c['End']:g} V"
        return f"AO{c['Channel']} {values}" + ("" if pattern in ("Ramp /", "Table") else f" ({pattern})")

    ramps = ", ".join(ramp(c) for c in config["sweepChannels"] if c.get("Enable?", True))
    return f"{ramps} in {config['sweepTime']:g} s"


def _state(lockin) -> str:
    return str(lockin.get_state()).strip().lower()


def _result_columns(message: StreamMessage) -> dict[str, np.ndarray]:
    """The AO, AI, X and Y samples of a results message, by column name."""
    columns = {}
    for item in message.data["Results (Dictionary)"]:
        if match := _RESULT.fullmatch(item["key"]):
            kind, number, ai, ref, quantity = match.groups()
            name = _column_name(kind, number) if kind else _column_name(quantity, ai, int(ref))
            values = np.atleast_1d(np.asarray(item["value"], dtype=float))
            if values.size:
                columns[name] = values
    return columns


def _column_name(kind: str, channel: int | str, ref: int = 1) -> str:
    return f"{kind}{channel}" if ref == 1 else f"{kind}{channel}.Ref{ref}"


def _column_order(name: str) -> tuple:
    kind, channel, ref = re.fullmatch(r"([A-Z]+)(\d+)(?:\.Ref(\d+))?", name).groups()
    return ("AO", "AI", "X", "Y").index(kind), int(ref or 1), int(channel)
