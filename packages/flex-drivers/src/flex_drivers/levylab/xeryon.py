"""Xeryon rotation stage (LevyLab IF app)."""

from __future__ import annotations

import time
from typing import Literal

from flex.protocols import ZMQInstrument
from flex_drivers.levylab._commands import IFRotatorCommands

_STATES = ("Scan Left", "Scan Right", "Stop")


class Xeryon(ZMQInstrument, IFRotatorCommands):
    """Xeryon rotator driver with Rotator capabilities."""

    lv_class = "Inst.Xeryon-Rotator.lvclass"

    def __init__(self, name: str = "xeryon", address: str = "tcp://localhost:20001", **kwargs):
        super().__init__(name, address, **kwargs)
        self.add_parameter("angle", getter=self.get_angle, unit="deg")

    def set_state(self, state: Literal["Scan Left", "Scan Right", "Stop"]) -> None:
        """Start a continuous scan in one direction, or stop the stage."""
        if state not in _STATES:
            raise ValueError(f"state must be one of {_STATES}, got {state!r}")
        self.call("setState", [state])

    def stop(self) -> None:
        """Stop the stage where it is."""
        self.set_state("Stop")

    def set_angle_and_wait(
        self,
        setpoint: float,
        rate: float,
        *,
        tolerance: float = 0.001,
        timeout: float | None = None,
        poll: float = 0.1,
    ) -> None:
        """Move to ``setpoint`` degrees and block until the app reports the move finished.

        Returns at once if the stage is idle within ``tolerance`` of the setpoint.
        ``timeout`` (seconds) bounds the whole move; None waits indefinitely.
        """
        status = self.get_angle_status()
        if status["finished"] and abs(status["angle"] - setpoint) < tolerance:
            return
        deadline = None if timeout is None else time.monotonic() + timeout

        def check() -> None:
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError(
                    f"{self.name} did not reach {setpoint} deg within {timeout} s"
                )

        self.set_angle(setpoint, rate)
        # the app keeps reporting the previous move as finished until this one starts
        started_by = time.monotonic() + max(1.0, 10 * poll)
        while self.get_angle_status()["finished"] and time.monotonic() < started_by:
            check()
            time.sleep(poll)
        while not self.get_angle_status()["finished"]:
            check()
            time.sleep(poll)
        self.log.info("Angle set to %s deg", setpoint)
