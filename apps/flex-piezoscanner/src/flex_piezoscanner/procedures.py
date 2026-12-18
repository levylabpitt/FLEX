"""Blocking versions of the scanner's background operations, for run scripts.

Each takes the instrument (``station.piezo``, or a local :class:`PiezoScanner`),
starts the operation, waits for it while the station stays free to abort, and
returns its :meth:`~flex_piezoscanner.instrument.PiezoScanner.task`::

    from flex_piezoscanner.procedures import scan, scan_series

    def run(station, gates=(0.0, 0.5, 1.0)):
        piezo = station.piezo
        return scan_series(piezo, station.keithley.voltage, gates,
                           center=[5, 5], size=[2, 2], pixels=128, line_time=0.05)
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from typing import Any

#: seconds between progress checks
POLL = 0.25


class ScanFailed(RuntimeError):
    """The operation ended in failure, or was stopped."""


def wait(piezo: Any, *, timeout: float | None = None, on_progress: Callable[[dict], None] | None = None,
         poll: float = POLL) -> dict[str, Any]:
    """Wait for the running operation and return its task. Raises :class:`ScanFailed` if it
    failed or was stopped, TimeoutError after ``timeout`` s (the operation is stopped)."""
    end = None if timeout is None else time.monotonic() + timeout
    while True:
        task = piezo.task()
        if task["status"] != "running":
            break
        if on_progress is not None:
            on_progress(task)
        if end is not None and time.monotonic() > end:
            piezo.stop()
            raise TimeoutError(f"{task['kind']} did not finish in {timeout:g} s; stopped")
        time.sleep(poll)
    if task["status"] in ("failed", "stopped"):
        raise ScanFailed(f"{task['kind']} {task['status']}" + (f": {task['error']}" if task["error"] else ""))
    return task


def scan(piezo: Any, *, timeout: float | None = None, on_progress: Callable[[dict], None] | None = None,
         **kwargs: Any) -> dict[str, Any]:
    """Run one scan (the arguments of ``start_scan``) and return its task, with the file in
    ``path``."""
    piezo.start_scan(**kwargs)
    return wait(piezo, timeout=timeout, on_progress=on_progress)


def sweep(piezo: Any, axis: str, start: float, stop: float, **kwargs: Any) -> list[dict[str, Any]]:
    """Sweep one axis and return the sweep (values and data per input)."""
    piezo.start_sweep(axis, start, stop, **kwargs)
    wait(piezo)
    return piezo.sweeps()


def locate(piezo: Any, axis: str, start: float, stop: float, *, go: bool = False,
           **kwargs: Any) -> float | None:
    """Find a feature along ``axis`` (the arguments of ``start_locate``) and return where it
    is (V), or None. ``go``: move there, arriving from below."""
    piezo.start_locate(axis, start, stop, **kwargs)
    found = wait(piezo)["result"]
    if go and found is not None:
        piezo.move(**{axis: found}, approach=True)
    return found


def optimize(piezo: Any, **kwargs: Any) -> dict[str, Any]:
    """Maximise or minimise an input over several axes (the arguments of ``start_optimize``)
    and return ``{"position", "value"}``; the stage ends on the optimum."""
    piezo.start_optimize(**kwargs)
    return wait(piezo)["result"]


def scan_series(piezo: Any, set_value: Callable[[Any], Any], values: Iterable[Any], *,
                settle: float = 0.0, name: str = "", **scan_kwargs: Any) -> list[dict[str, Any]]:
    """One scan at each of ``values`` of something else: ``set_value(v)`` (a parameter of
    another instrument, a function), then ``settle`` s, then the scan. Each file's name
    carries the value. Returns ``[{"value", "path", "task"}]``."""
    out = []
    for v in values:
        set_value(v)
        if settle:
            time.sleep(settle)
        task = scan(piezo, name=f"{name}_{v:g}" if isinstance(v, (int, float)) else f"{name}_{v}",
                    **scan_kwargs)
        out.append({"value": v, "path": task["path"], "task": task})
    return out
