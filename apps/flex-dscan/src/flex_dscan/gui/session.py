"""The window's link to its d-scan: one worker thread, the latest state, and signals.

The session holds a d-scan instrument, the app's own or a FLEX station's (the
window cannot tell them apart), and a :class:`~flex.gui.worker.Worker` that
makes every call to it. Between jobs the worker keeps the window current: the
device state twice a second, live spectra while nothing else runs, and a
running scan or retrieval, wherever it was started (here, or by a run on the
station). When one finishes, its result is fetched and handed to the tabs.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import numpy as np
from PySide6.QtCore import QObject, Signal

from flex.gui.worker import Worker

log = logging.getLogger("flex_dscan")

STATE_EVERY_S = 0.5


def arrays(d: dict[str, Any] | None) -> dict[str, Any] | None:
    """A result with its lists as numpy arrays (2D for traces)."""
    if d is None:
        return None
    return {k: (np.asarray(v, dtype=float) if isinstance(v, list) and v and not isinstance(v[0], str) else v)
            for k, v in d.items()}


class Session(QObject):
    state_changed = Signal(dict)
    spectrum = Signal(str, object, object)  # "linear" | "shg", wavelength, counts
    busy = Signal(str, bool)  # job name, running
    progress = Signal(str, float, str)  # name, fraction, message
    scan_result = Signal(object)  # dict with arrays, or None
    retrieval_result = Signal(object)

    def __init__(self, dscan: Any, *, sim: bool, station: Any = None, server: Any = None):
        """``station``: the client the d-scan is reached through. ``server``: this app's own
        server (:class:`flex.appkit.AppServer`) when the app owns the device and serves it to
        FLEX; ``station`` is then a client of that server."""
        super().__init__()
        self.dscan, self.sim, self.station, self.server = dscan, sim, station, server
        through_flex = station is not None and server is None
        self.station_name = station.name if through_flex else None
        self.station_address = station.address if through_flex else ""
        self.state: dict[str, Any] = {}
        self.live = True
        self.last_scan: dict[str, Any] | None = None
        self.last_retrieval: dict[str, Any] | None = None
        self._last_state = 0.0
        self._task: tuple | None = None  # (id, kind, status) last seen
        self._first = True
        self.worker = Worker(idle=self._idle, idle_interval=0.15)
        self.worker.job_started.connect(lambda name, quiet: None if quiet else self.busy.emit(name, True))
        self.worker.job_progress.connect(self.progress)
        self.worker.job_finished.connect(self._job_finished)
        self.worker.start()

    # -- jobs ------------------------------------------------------------------------------

    def run(self, name: str, fn, on_done=None, quiet: bool = False) -> None:
        """Run ``fn(ctx)`` on the worker; errors go to the log (and so to the window)."""
        def done(result):
            if on_done is not None:
                on_done(result)

        self.worker.run_job(name, fn, on_done=done, on_error=lambda e: None, quiet=quiet)

    def _job_finished(self, _id: int, _result: Any, _error: str) -> None:
        if not self.worker.busy:
            self.busy.emit("", False)
        self._last_state = 0.0  # refresh right away

    def cancel(self) -> None:
        self.worker.cancel()

    # -- the idle loop (worker thread) -------------------------------------------------------

    def _idle(self) -> None:
        now = time.monotonic()
        task = self.state.get("task") or {}
        running = task.get("status") == "running"
        if running or now - self._last_state >= STATE_EVERY_S:
            self._last_state = now
            self.state = self.dscan.state()
            self.state_changed.emit(self.state)
            task = self.state["task"]
            running = task["status"] == "running"
            self._follow(task)
        if self._first:
            self._first = False
            self._fetch_results()
        if running or not self.live:
            return
        for which in (("linear", "shg") if self.state.get("has_linear", True) else ("shg",)):
            data = self.dscan.spectrum(which)
            self.spectrum.emit(which, np.asarray(data["wavelength_nm"]), np.asarray(data["counts"]))

    def _follow(self, task: dict[str, Any]) -> None:
        seen = (task.get("id"), task["kind"], task["status"])
        if seen != self._task:
            # a quick task can start and finish between two polls, so any new "done" counts
            if self._task is not None and task["status"] == "done":
                self._fetch_results(task["kind"])
            if task["status"] == "running":
                self.progress.emit(task["kind"], task.get("progress") or 0.0, f"{task['kind']} running")
            self._task = seen
        elif task["status"] == "running":
            self.progress.emit(task["kind"], task.get("progress") or 0.0,
                               f"{task['kind']}: {task.get('elapsed_s') or 0:.0f} s")

    def _fetch_results(self, kind: str | None = None) -> None:
        if kind in (None, "scan"):
            self.last_scan = arrays(self.dscan.scan_result(True))
            self.scan_result.emit(self.last_scan)
        if kind in (None, "retrieval", "scan"):
            self.last_retrieval = arrays(self.dscan.retrieval_result(True)) if kind != "scan" else None
            self.retrieval_result.emit(self.last_retrieval)

    def fetch_results(self) -> None:
        """Fetch the latest results again (from a job on the worker)."""
        self._fetch_results()

    # -- shutting down ---------------------------------------------------------------------

    def shutdown(self) -> None:
        self.worker.stop()
        try:
            if self.station is not None:
                self.station.close()
            if self.server is not None:  # ours: stop serving, then close the device
                device = self.server.station.instruments.get("dscan")
                self.server.close()
                if device is not None:
                    device.close()
            elif self.station is None:
                self.dscan.close()
        except Exception as e:
            log.warning("closing: %s", e)
