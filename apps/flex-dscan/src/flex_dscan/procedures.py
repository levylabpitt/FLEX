"""Procedures with the d-scan: several operations in a row, for run scripts, the app and AI agents.

Each takes the d-scan instrument, either a station's (``station.dscan`` in a run)
or a local :class:`~flex_drivers.sphere.dscan.DScan`, and uses only its operations.
Signals from other instruments come in as a function, so the same procedure works
with a lock-in, a photodiode or anything else the station has::

    from flex_dscan.procedures import optimize_insertion

    def run(station, channel=1):
        return optimize_insertion(station.dscan, read=lambda: station.lockin.get_lockin_result(channel, "Mean"))
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import numpy as np

#: Seconds between polls of a running scan or retrieval.
POLL_S = 0.2


class ProcedureError(RuntimeError):
    pass


# -- a signal against the wedge insertion -------------------------------------------------------


def scan_insertion(dscan: Any, positions_mm: list[float] | np.ndarray, read: Callable[[], float], *,
                   settle_s: float = 0.2, averages: int = 1, measurement: Any = None,
                   progress: Callable[[float, str], None] | None = None) -> dict[str, Any]:
    """Move the wedges through ``positions_mm`` and record ``read()`` at each.

    ``read`` returns one number: a lock-in's DC channel, a photodiode, a counter.
    ``averages`` reads are averaged per point after ``settle_s`` seconds. With a
    FLEX ``measurement`` (``exp.measurement(...)``) every point is also recorded
    as a row. Returns positions, values and their standard error.
    """
    positions = [float(p) for p in positions_mm]
    if len(positions) < 2:
        raise ValueError("give at least two positions")
    values, errors = [], []
    for i, position in enumerate(positions):
        move(dscan, position)
        if settle_s:
            time.sleep(settle_s)
        reads = [float(read()) for _ in range(max(1, int(averages)))]
        value = float(np.mean(reads))
        error = float(np.std(reads) / np.sqrt(len(reads))) if len(reads) > 1 else 0.0
        values.append(value)
        errors.append(error)
        if measurement is not None:
            measurement.add_row(insertion_mm=position, signal=value, signal_error=error)
        if progress is not None:
            progress((i + 1) / len(positions), f"{position:.3f} mm: {value:.6g}")
        print(f"{position:8.3f} mm  {value:.6g}", flush=True)
    best, worst = int(np.argmax(values)), int(np.argmin(values))
    return {"positions_mm": positions, "values": values, "errors": errors,
            "max_mm": positions[best], "max_value": values[best],
            "min_mm": positions[worst], "min_value": values[worst]}


def optimize_insertion(dscan: Any, read: Callable[[], float], *, start_mm: float | None = None,
                       stop_mm: float | None = None, points: int = 21, refine_points: int = 11,
                       settle_s: float = 0.2, averages: int = 1, minimize: bool = False,
                       measurement: Any = None) -> dict[str, Any]:
    """Find the insertion where ``read()`` is largest (``minimize``: smallest), and go there.

    A coarse scan over ``start_mm``..``stop_mm`` (default: the whole range), then a
    finer one across the two coarse steps around the best point; the best position
    is the vertex of a parabola through the fine points around their best one, when
    the curve is peaked, else the best fine point. The wedges are left there and the
    signal is read once more to confirm.
    """
    state = dscan.state()
    lo, hi = state["full_range_mm"]
    start = lo if start_mm is None else max(lo, float(start_mm))
    stop = hi if stop_mm is None else min(hi, float(stop_mm))
    if stop <= start:
        raise ValueError(f"the range {start}..{stop} mm is empty (the wedges cover {lo}..{hi} mm)")
    sign = -1.0 if minimize else 1.0
    coarse = scan_insertion(dscan, np.linspace(start, stop, int(points)), read, settle_s=settle_s,
                            averages=averages, measurement=measurement)
    step = (stop - start) / (int(points) - 1)
    centre = coarse["positions_mm"][int(np.argmax(sign * np.asarray(coarse["values"])))]
    fine = scan_insertion(dscan, np.linspace(max(lo, centre - step), min(hi, centre + step), int(refine_points)),
                          read, settle_s=settle_s, averages=averages, measurement=measurement)
    best_mm, how = _vertex(np.asarray(fine["positions_mm"]), sign * np.asarray(fine["values"]))
    move(dscan, best_mm)
    if settle_s:
        time.sleep(settle_s)
    final = float(np.mean([float(read()) for _ in range(max(1, int(averages)))]))
    return {"best_mm": best_mm, "value_at_best": final, "found_by": how, "coarse": coarse, "fine": fine}


def move(dscan: Any, position_mm: float, *, timeout_s: float = 600.0) -> None:
    """Move the wedges and wait until they are there. The move runs in the instrument's
    background, so a slow one never outlasts a station call's timeout."""
    dscan.start_move(float(position_mm))
    task = wait_for(dscan, timeout_s=timeout_s)
    if task["status"] != "done":
        raise ProcedureError(f"the move to {position_mm} mm {task['status']}"
                             + (f": {task['error']}" if task.get("error") else ""))


def sweep(dscan: Any, start_mm: float, stop_mm: float, speed_mm_s: float, *,
          read: Callable[[], float] | None = None, interval_s: float = 0.05, measurement: Any = None,
          progress: Callable[[float, str], None] | None = None,
          cancelled: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Move continuously from ``start_mm`` to ``stop_mm`` at ``speed_mm_s``, reading a signal on the way.

    The wedges first go to ``start_mm`` at full speed. During the sweep ``read()``
    (if given) is sampled every ``interval_s``; each sample's position is worked out
    from the time since the sweep began and the speed, since the stage cannot be
    read while it moves (acceleration at the ends makes the first and last samples
    slightly off). Without ``read`` the stage just sweeps, for a measurement made
    elsewhere. The speed is set back to what it was. Returns the times, positions
    and values, and how long the sweep took.
    """
    state = dscan.state()
    lo, hi = state["full_range_mm"]
    for p in (start_mm, stop_mm):
        if not lo <= float(p) <= hi:
            raise ValueError(f"{p} mm is outside the wedges' range {lo}..{hi} mm")
    s_lo, s_hi = state["speed_range_mm_s"]
    if not s_lo <= float(speed_mm_s) <= s_hi:
        raise ValueError(f"speed {speed_mm_s} mm/s is outside {s_lo:.3g}..{s_hi:.3g} mm/s")
    before = state["speed_mm_s"]
    times, positions, values = [], [], []
    try:
        dscan.set_speed(s_hi)
        move(dscan, start_mm)
        dscan.set_speed(float(speed_mm_s))
        direction = 1.0 if stop_mm >= start_mm else -1.0
        span = abs(float(stop_mm) - float(start_mm))
        t0 = time.monotonic()
        started_at = time.time()  # wall clock, to line the sweep up with a waveform recorded elsewhere
        dscan.start_move(float(stop_mm))
        while True:
            task = dscan.task()
            t = time.monotonic() - t0
            position = float(start_mm) + direction * min(t * float(speed_mm_s), span)
            if read is not None:
                value = float(read())
                times.append(t)
                positions.append(position)
                values.append(value)
                if measurement is not None:
                    measurement.add_row(time_s=t, insertion_mm=position, signal=value)
            if progress is not None:
                progress(min(t * float(speed_mm_s) / max(span, 1e-12), 1.0), f"{position:.3f} mm")
            if task["status"] != "running":
                break
            if cancelled is not None and cancelled():
                raise ProcedureError("the sweep was cancelled (the stage finishes its move)")
            time.sleep(interval_s if read is not None else POLL_S)
        if task["status"] != "done":
            raise ProcedureError(f"the sweep {task['status']}" + (f": {task['error']}" if task.get("error") else ""))
        duration = time.monotonic() - t0
    finally:
        try:
            wait_for(dscan, timeout_s=600)
            dscan.set_speed(before)
        except Exception as e:  # report the sweep's own error, not this one
            print(f"could not restore the speed: {e}", flush=True)
    return {"start_mm": float(start_mm), "stop_mm": float(stop_mm), "speed_mm_s": float(speed_mm_s),
            "started_at": started_at, "duration_s": duration, "expected_s": span / float(speed_mm_s),
            "times_s": times, "positions_mm": positions, "values": values}


def _vertex(x: np.ndarray, y: np.ndarray) -> tuple[float, str]:
    i = int(np.argmax(y))
    lo, hi = max(0, i - 2), min(len(x), i + 3)
    if hi - lo >= 3:
        a, b, _ = np.polyfit(x[lo:hi], y[lo:hi], 2)
        if a < 0:
            vertex = -b / (2 * a)
            if x[lo] <= vertex <= x[hi - 1]:
                return float(vertex), "parabola fit"
    return float(x[i]), "best point"


# -- d-scan measurements -----------------------------------------------------------------------------


def wait_for(dscan: Any, *, timeout_s: float = 600.0, progress: Callable[[float, str], None] | None = None,
             cancelled: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Poll the instrument's running scan or retrieval until it ends; cancel it if ``cancelled()``."""
    deadline = time.monotonic() + timeout_s
    while True:
        task = dscan.task()
        if task["status"] != "running":
            return task
        if cancelled is not None and cancelled():
            dscan.cancel()
        elif time.monotonic() > deadline:
            dscan.cancel()
            raise TimeoutError(f"the {task['kind']} did not finish within {timeout_s:.0f} s")
        if progress is not None:
            progress(task["progress"] or 0.0, f"{task['kind']}: {task['elapsed_s']:.0f} s")
        time.sleep(POLL_S)


def measure_pulse(dscan: Any, *, iterations: int = 500, timeout_s: float = 900.0,
                  progress: Callable[[float, str], None] | None = None,
                  cancelled: Callable[[], bool] | None = None) -> dict[str, Any]:
    """A d-scan and its retrieval: what the pulse is.

    Returns the pulse width, the transform limit, their ratio, the retrieval error,
    the phase fit (GDD, TOD... in fs^n at the reference insertion) and the
    insertion of maximum SHG.
    """
    def part(lo: float, hi: float):
        return None if progress is None else (lambda f, m: progress(lo + (hi - lo) * f, m))

    dscan.start_scan()
    task = wait_for(dscan, timeout_s=timeout_s, progress=part(0.0, 0.6), cancelled=cancelled)
    if task["status"] != "done":
        raise ProcedureError(f"the scan {task['status']}" + (f": {task['error']}" if task["error"] else ""))
    dscan.start_retrieval(int(iterations))
    task = wait_for(dscan, timeout_s=timeout_s, progress=part(0.6, 1.0), cancelled=cancelled)
    if task["status"] != "done":
        raise ProcedureError(f"the retrieval {task['status']}" + (f": {task['error']}" if task["error"] else ""))
    return summary(dscan.retrieval_result(), dscan.scan_result())


def compress(dscan: Any, *, iterations: int = 300, **kwargs: Any) -> dict[str, Any]:
    """Measure the pulse, then move the wedges to the insertion of maximum SHG, where the
    pulse is shortest. Returns the measurement and where the wedges went."""
    result = measure_pulse(dscan, iterations=iterations, **kwargs)
    target = result["max_shg_position_mm"]
    lo, hi = dscan.state()["full_range_mm"]
    if target is None or not lo <= target <= hi:
        raise ProcedureError(f"the maximum SHG ({target} mm) is outside the wedges' range {lo}..{hi} mm")
    move(dscan, target)
    return {**result, "moved_to_mm": target}


def summary(retrieval: dict[str, Any] | None, scan: dict[str, Any] | None = None) -> dict[str, Any]:
    """The numbers a person wants from a retrieval, without the arrays."""
    if retrieval is None:
        raise ProcedureError("there is no retrieval")
    meta = retrieval["metadata"]
    width, tl = meta.get("pulse_width_fs"), meta.get("tl_pulse_width_fs")
    fit = retrieval.get("phase_fit") or {}
    coefficients = list(fit.get("coefficients") or [])
    names = ["phase", "group delay", "GDD", "TOD", "FOD", "5th order"]
    terms = {f"{names[i] if i < len(names) else f'order {i}'} (fs^{i})": c for i, c in enumerate(coefficients)}
    return {
        "pulse_width_fs": width,
        "tl_pulse_width_fs": tl,
        "ratio_to_tl": (width / tl) if width and tl else None,
        "relative_peak_power": meta.get("relative_peak_power"),
        "retrieval_error": meta.get("error"),
        "center_wavelength_nm": meta.get("center_wavelength_nm"),
        "max_shg_position_mm": meta.get("max_shg_position_mm"),
        "reference_position_mm": retrieval.get("reference_position_mm"),
        "phase_fit": {"wavelength0_nm": fit.get("wavelength0_nm"), "terms": terms},
        "scan": (scan or {}).get("metadata"),
    }
