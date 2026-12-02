"""The one thread an app window uses to talk to its instrument.

An instrument is not reentrant and a call through a station can take a while,
so a window never calls its instrument from the GUI thread. It hands jobs to
a :class:`Worker`, which runs them one at a time and reports back with Qt
signals; between jobs it runs the window's idle task (a live readout, say).

::

    worker = Worker(idle=lambda: window.refresh_live(), idle_interval=0.1)
    worker.run_job("Move", lambda ctx: dscan.move_to(1.5), on_done=..., on_error=...)

A job receives a :class:`JobContext` to report progress and to see whether the
user asked to cancel it.
"""

from __future__ import annotations

import itertools
import logging
import queue
import time
import traceback
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal

log = logging.getLogger("flex.gui")


class Cancelled(Exception):
    """Raised inside a job when the user cancelled it."""


class JobContext:
    def __init__(self, worker: Worker, name: str):
        self._worker, self.name = worker, name

    @property
    def cancelled(self) -> bool:
        return self._worker._cancel

    def check(self) -> None:
        """Stop the job here if the user cancelled it."""
        if self._worker._cancel:
            raise Cancelled()

    def progress(self, fraction: float, message: str = "") -> None:
        self.check()
        self._worker.job_progress.emit(self.name, float(fraction), message)


class _Job:
    _ids = itertools.count(1)

    def __init__(self, name: str, fn: Callable[[JobContext], Any], on_done, on_error, quiet: bool):
        self.id = next(self._ids)
        self.name, self.fn, self.on_done, self.on_error, self.quiet = name, fn, on_done, on_error, quiet


class Worker(QThread):
    """Runs jobs one at a time; runs ``idle`` every ``idle_interval`` seconds in between."""

    job_started = Signal(str, bool)  # name, quiet
    job_progress = Signal(str, float, str)  # name, fraction, message
    job_finished = Signal(int, object, str)  # id, result, error ("" if it worked)

    def __init__(self, idle: Callable[[], None] | None = None, idle_interval: float = 0.1,
                 parent: QObject | None = None):
        super().__init__(parent)
        self.idle, self.idle_interval = idle, idle_interval
        self._queue: queue.Queue[_Job] = queue.Queue()
        self._callbacks: dict[int, _Job] = {}
        self._stop = False
        self._cancel = False
        self.paused = False  # no idle task while True (the window paused its live view)
        self.job_finished.connect(self._finished)

    # -- from the GUI thread ---------------------------------------------------------------

    def run_job(self, name: str, fn: Callable[[JobContext], Any], on_done: Callable[[Any], None] | None = None,
                on_error: Callable[[str], None] | None = None, quiet: bool = False) -> int:
        """Queue ``fn(ctx)``; ``on_done(result)`` or ``on_error(message)`` run on the GUI thread."""
        job = _Job(name, fn, on_done, on_error, quiet)
        self._callbacks[job.id] = job
        self._queue.put(job)
        return job.id

    @property
    def busy(self) -> bool:
        return bool(self._callbacks)

    def cancel(self) -> None:
        self._cancel = True

    def stop(self, wait_ms: int = 5000) -> None:
        self._stop = True
        self.wait(wait_ms)

    def _finished(self, job_id: int, result: Any, error: str) -> None:
        job = self._callbacks.pop(job_id, None)
        if job is None:
            return
        if error:
            if error != "cancelled":
                log.error("%s failed: %s", job.name, error)
            else:
                log.warning("%s cancelled", job.name)
            if job.on_error:
                job.on_error(error)
        elif job.on_done:
            job.on_done(result)

    # -- the thread ---------------------------------------------------------------------

    def run(self) -> None:
        next_idle = 0.0
        while not self._stop:
            try:
                job = self._queue.get(timeout=0.02)
            except queue.Empty:
                job = None
            if job is not None:
                self._run(job)
                continue
            if self.idle and not self.paused and time.monotonic() >= next_idle:
                next_idle = time.monotonic() + self.idle_interval
                try:
                    self.idle()
                except Exception as e:  # keep going; the window shows the error
                    log.debug("idle task failed: %s", e)

    def _run(self, job: _Job) -> None:
        self._cancel = False
        self.job_started.emit(job.name, job.quiet)
        try:
            result, error = job.fn(JobContext(self, job.name)), ""
        except Cancelled:
            result, error = None, "cancelled"
        except Exception as e:
            result, error = None, _message(e)
            log.debug(traceback.format_exc())
        self.job_finished.emit(job.id, result, error)


def _message(e: Exception) -> str:
    """An error as a person should read it: the station's refusals without their wrapping."""
    text = str(e)
    for prefix in ("link: call failed: ", "link: "):
        if text.startswith(prefix):
            text = text[len(prefix):]
    return text or type(e).__name__
