"""A run's measurements, as they are recorded, for the dashboard's live plot.

Inside a run (the runner sets ``FLEX_RUN_DIR``), a measurement hands every row it
records to a :class:`MeasurementFeed` as well as to its data file. The feed does not
read any instrument and never touches the data file: it gets the values the script
already has. ``add_row`` only appends to a list; a background thread writes the
batches every :data:`INTERVAL` seconds to ``data.jsonl`` in the run's folder, which the
runner reads the way it reads the run's log. If that thread falls behind, the oldest
rows waiting are dropped (and counted), never the measurement's own.

Lines of ``data.jsonl``, one JSON object each::

    {"t": "start", "id": ..., "name": ..., "ts": ..., "columns": [{"name", "unit", "role", "values"?}]}
    {"t": "rows", "id": ..., "rows": [[...], ...], "dropped": n}
    {"t": "end", "id": ..., "ts": ..., "aborted": bool}

``role`` is ``axis`` (a swept quantity, outer first, with its ``values`` when known),
``measured`` (read at every point) or ``column`` (given in the rows).
"""

from __future__ import annotations

import atexit
import json
import math
import os
import threading
import time
from pathlib import Path
from typing import Any

FILE = "data.jsonl"
INTERVAL = 0.25  # seconds between batches
MAX_WAITING = 50_000  # rows held back at most, if writing stalls


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


class _Writer:
    """One per process: the thread that writes every feed's batches, in order."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._waiting: list[dict] = []  # messages, in order; "rows" messages grow in place
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="flex-livefeed")
        self._thread.start()
        atexit.register(self.flush)

    def put(self, message: dict) -> None:
        with self._lock:
            self._waiting.append(message)
        if message["t"] != "rows":
            self._wake.set()

    def add_row(self, mid: str, row: list) -> None:
        with self._lock:
            last = self._waiting[-1] if self._waiting else None
            if last is None or last["t"] != "rows" or last["id"] != mid:
                last = {"t": "rows", "id": mid, "rows": [], "dropped": 0}
                self._waiting.append(last)
            last["rows"].append(row)
            if len(last["rows"]) > MAX_WAITING:
                del last["rows"][0]
                last["dropped"] += 1

    def flush(self) -> None:
        with self._lock:
            waiting, self._waiting = self._waiting, []
        if not waiting:
            return
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                for m in waiting:
                    if m["t"] == "rows" and not m["dropped"]:
                        m = {k: v for k, v in m.items() if k != "dropped"}
                    f.write(json.dumps(m, separators=(",", ":")) + "\n")
        except OSError:
            pass  # the live plot is a view: losing it must never stop a measurement

    def _loop(self) -> None:
        while True:
            self._wake.wait(INTERVAL)
            self._wake.clear()
            self.flush()


_writer: _Writer | None = None
_writer_lock = threading.Lock()


def _process_writer() -> _Writer | None:
    global _writer
    run_dir = os.environ.get("FLEX_RUN_DIR")
    if not run_dir:
        return None
    with _writer_lock:
        if _writer is None or _writer.path.parent != Path(run_dir):
            _writer = _Writer(Path(run_dir) / FILE)
        return _writer


class MeasurementFeed:
    """What one measurement sends to the live plot. Does nothing outside a run."""

    def __init__(self, measurement_id: str, name: str = ""):
        self.id = measurement_id
        self.name = name
        self._writer = _process_writer()
        self._columns: list[str] = []

    @property
    def active(self) -> bool:
        return self._writer is not None

    def start(self, columns: list[dict]) -> None:
        """``columns``: ``{"name", "unit", "role", "values"?}``, in the data file's order."""
        if self._writer is None:
            return
        self._columns = [c["name"] for c in columns]
        cols = []
        for c in columns:
            c = {k: v for k, v in c.items() if v is not None}
            if "values" in c:
                values = [_num(v) for v in c["values"]]
                c["values"] = values if all(v is not None for v in values) else None
                c["count"] = len(values)
                if c["values"] is None:
                    del c["values"]
            cols.append(c)
        self._writer.put({"t": "start", "id": self.id, "name": self.name, "ts": time.time(), "columns": cols})

    def row(self, values: dict[str, Any]) -> None:
        if self._writer is None or not self._columns:
            return
        self._writer.add_row(self.id, [_num(values.get(name)) for name in self._columns])

    def end(self, aborted: bool = False) -> None:
        if self._writer is None:
            return
        self._writer.put({"t": "end", "id": self.id, "ts": time.time(), "aborted": aborted})
        self._writer.flush()


def read(path: Path, offset: int = 0) -> tuple[list[dict], int]:
    """The whole lines of ``path`` from byte ``offset``; returns them and the new offset."""
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            chunk = f.read()
    except FileNotFoundError:
        return [], offset
    end = chunk.rfind(b"\n") + 1  # a line still being written waits for the next read
    out = []
    for line in chunk[:end].splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out, offset + end


class RunData:
    """The runner's copy of one run's measurements, built from ``data.jsonl``."""

    MAX_ROWS = 500_000  # per measurement; the oldest go first past it

    def __init__(self, path: Path):
        self.path = path
        self.offset = 0
        self.measurements: list[dict] = []

    def update(self) -> None:
        messages, self.offset = read(self.path, self.offset)
        by_id = {m["id"]: m for m in self.measurements}
        for msg in messages:
            if msg.get("t") == "start":
                m = {"id": msg["id"], "name": msg.get("name", ""), "columns": msg.get("columns", []),
                     "started": msg.get("ts"), "ended": None, "aborted": False, "rows": [],
                     "first": 0, "dropped": 0}
                self.measurements.append(m)
                by_id[m["id"]] = m
            elif (m := by_id.get(msg.get("id"))) is not None:
                if msg["t"] == "rows":
                    m["rows"].extend(msg.get("rows", []))
                    m["dropped"] += msg.get("dropped", 0)
                    extra = len(m["rows"]) - self.MAX_ROWS
                    if extra > 0:
                        del m["rows"][:extra]
                        m["first"] += extra
                elif msg["t"] == "end":
                    m["ended"], m["aborted"] = msg.get("ts"), bool(msg.get("aborted"))

    def view(self, measurement: str = "", since: int = 0, limit: int = 100_000) -> dict:
        """Every measurement's outline, and the rows of one (the latest unless named)
        from row ``since`` on, at most ``limit`` of them."""
        outline = [{k: v for k, v in m.items() if k not in ("rows", "first")}
                   | {"count": m["first"] + len(m["rows"])} for m in self.measurements]
        m = next((x for x in self.measurements if x["id"] == measurement), None) \
            or (self.measurements[-1] if self.measurements else None)
        if m is None:
            return {"measurements": outline, "id": None, "start": 0, "rows": []}
        start = max(since, m["first"])
        rows = m["rows"][start - m["first"]: start - m["first"] + max(0, limit)]
        return {"measurements": outline, "id": m["id"], "start": start, "rows": rows}
