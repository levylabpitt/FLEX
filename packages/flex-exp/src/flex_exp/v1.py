"""The FLEX v1 ``Experiment`` calling conventions, on the v2 class.

v1::

    exp = Experiment("jane.doe", notes="first cooldown")
    lockin = exp.init(Lockin)
    with exp.new_measurement(notes="gate sweep") as m:
        ...
    exp.end()

Records go to the v2 metadata store (``flex_*`` tables), not to v1's ``exp``
and ``meas`` tables. Reached through ``flex.exp``; new code uses
:class:`flex_exp.Experiment`.
"""

from __future__ import annotations

from typing import Any

from flex_exp.experiment import Experiment as _Experiment
from flex_exp.measurement import Measurement


class Experiment(_Experiment):
    def __init__(self, user: str = "", notes: str = "", enable_cell_log: bool = True, **kwargs: Any):
        super().__init__(user, cell_log=enable_cell_log, **kwargs)
        if notes:
            self.note(notes)

    def init(self, cls: type, name: str | None = None, *args: Any, **kwargs: Any) -> Any:
        """v1's ``exp.init(Lockin)``: build an instrument and register it under ``name``."""
        instrument = cls(*args, **kwargs)
        return self.add_instrument(instrument, name or cls.__name__)

    def new_measurement(self, notes: str = "") -> Measurement:
        """v1's name for :meth:`measurement`; ``notes`` becomes a note on it."""
        measurement = self.measurement()
        if notes:
            self.note(notes, measurement_id=measurement.id)
        return measurement


__all__ = ["Experiment", "Measurement"]
