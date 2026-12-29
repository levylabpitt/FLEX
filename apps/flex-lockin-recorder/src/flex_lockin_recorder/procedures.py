"""For run scripts: sweeps that wait for their data.

::

    from flex_lockin_recorder.procedures import load, sweep

    iv = load(sweep(station.recorder, channel=1, start=-0.1, end=0.1, sweep_time=30))
    iv["AO1"], iv["AI1"]
"""

from __future__ import annotations

import time
from typing import Any

from flex_lockin_recorder.tdms import load

__all__ = ["load", "run_sweep", "sweep", "wait_for_sweep"]


def sweep(recorder: Any, channel: int, start: float, end: float, sweep_time: float, *, wait: float = 1.0,
          pattern: str = "Ramp /") -> str:
    """Ramp one output (volts, seconds), and return the path of its file."""
    return wait_for_sweep(recorder, recorder.sweep_output(channel, start, end, sweep_time, wait, pattern))


def run_sweep(recorder: Any, config: dict | None = None) -> str:
    """Take a sweep given in the format of the lock-in's ``set_sweep``, or the one set in the
    window, and return the path of its file."""
    return wait_for_sweep(recorder, recorder.start_sweep(config))


def wait_for_sweep(recorder: Any, number: int) -> str:
    """The path of sweep ``number`` once it is saved. A script that is interrupted stops it."""
    try:
        while True:
            state = recorder.get_state()["sweep"]
            if state["number"] != number:
                raise RuntimeError(f"sweep {number} is not the last one any more")
            if not state["running"]:
                break
            time.sleep(0.2)
    except KeyboardInterrupt:
        recorder.stop_sweep()
        raise
    if state["error"]:
        raise RuntimeError(f"the sweep failed: {state['error']}")
    return state["path"]
