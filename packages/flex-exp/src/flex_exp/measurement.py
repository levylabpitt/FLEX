"""One measurement = one data file + one metadata record."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

import numpy as np

from flex.data import ColumnSpec, FilePointer
from flex.instrument import Parameter
from flex.livefeed import MeasurementFeed
from flex.metadata import MeasurementRecord

if TYPE_CHECKING:
    from flex_exp.experiment import Experiment


class Measurement:
    """Context manager owning one measurement's data file.

    Two styles, freely mixed:

    * push rows yourself::

        with exp.measurement("IV") as m:
            m.add_row(voltage=v, current=i)

    * register parameters, then read them per point::

        with exp.measurement("gate sweep") as m:
            m.register(lockin.x, lockin.y)
            m.read_point(gate=0.1)      # reads registered params, records the row

    On exit the file is finalized (uploaded, if the storage backend is remote)
    and the metadata record updated — including an ``aborted`` flag if the
    block was left through an exception.
    """

    def __init__(
        self,
        experiment: Experiment,
        name: str = "",
        *,
        writer: str | None = None,
    ):
        from flex_exp.experiment import new_id

        self.experiment = experiment
        self.name = name
        self.id = new_id()
        self.rows = 0
        self.file: FilePointer | None = None
        self.start_time: datetime | None = None
        self.end_time: datetime | None = None
        self._writer_name = writer or experiment.config.data.writer
        self._writer = experiment.config.build_writer(writer)
        self._specs: list[tuple[str, Callable[[], Any] | None, str]] = []
        self._declared = False
        self._path = None
        self._axes: dict[str, Any] = {}  # declared axis name -> its values, when known
        self._feed: MeasurementFeed | None = None  # the run's live plot, inside a run

    # -- declaring what gets recorded ------------------------------------

    def register(self, *parameters: Parameter, **named: Parameter | Callable[[], Any]) -> Measurement:
        """Declare quantities read on every :meth:`read_point`.

        Positional arguments must be :class:`Parameter` (column name and unit
        come from the parameter). Keyword arguments name the column explicitly
        and may be a Parameter or any zero-argument callable.
        """
        if self._declared:
            raise RuntimeError("register() must be called before the first data point")
        for p in parameters:
            if not isinstance(p, Parameter):
                raise TypeError(f"register() positional args must be Parameters, got {p!r}; "
                                "use a keyword argument for plain callables")
            self._specs.append((p.full_name, p.get, p.unit))
        for key, v in named.items():
            if isinstance(v, Parameter):
                self._specs.append((key, v.get, v.unit))
            elif callable(v):
                self._specs.append((key, v, ""))
            else:
                raise TypeError(f"'{key}' must be a Parameter or callable, got {v!r}")
        return self

    def declare(self, name: str, unit: str = "", *, values: Any = None) -> None:
        """Declare a column that is supplied per row (e.g. a sweep setpoint). ``values``:
        the values it will take, when known (a :class:`Scan` gives them), so a live plot
        can lay out the scan and count its progress."""
        if self._declared:
            raise RuntimeError("declare() must be called before the first data point")
        self._specs.append((name, None, unit))
        if values is not None:
            self._axes[name] = list(values)

    # -- recording data ------------------------------------------------------

    def add_row(self, **values: Any) -> None:
        """Append one data point. Columns are fixed by the first row."""
        if not self._declared:
            self._declare_columns(values.keys())
        self._writer.append(values)
        self.rows += 1
        if self._feed is not None:
            self._feed.row(values)

    def read_point(self, **setpoints: Any) -> dict[str, Any]:
        """Read every registered parameter, merge ``setpoints``, record the row."""
        values = {name: getter() for name, getter, _ in self._specs if getter is not None}
        values.update(setpoints)
        self.add_row(**values)
        return values

    def add_array(self, name: str, data: np.ndarray, *, attrs: dict[str, Any] | None = None) -> None:
        """Store a named free-form array (spectrum, waveform, image)."""
        self._writer.write_array(name, data, attrs=attrs)

    def add_note(self, text: str) -> None:
        self.experiment.note(text, measurement_id=self.id)

    # -- lifecycle ---------------------------------------------------------

    def __enter__(self) -> Measurement:
        exp = self.experiment
        self.start_time = datetime.now()
        self._path = exp.storage.new_measurement_path(exp.id, self.id, self._writer.suffix)
        self._writer.open(
            self._path,
            metadata={
                "experiment_id": exp.id,
                "measurement_id": self.id,
                "name": self.name,
                "user": exp.user,
                "start_time": self.start_time.isoformat(sep=" ", timespec="seconds"),
                "snapshot": exp.snapshot(),
            },
        )
        exp._record(
            lambda db: db.record_measurement_start(
                MeasurementRecord(
                    id=self.id, experiment_id=exp.id, name=self.name, start_time=self.start_time
                )
            )
        )
        self._feed = MeasurementFeed(self.id, self.name)
        exp.events.emit("measurement.start", experiment=exp, measurement=self)
        exp.log.info("Measurement %s started%s", self.id, f" ({self.name})" if self.name else "")
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        exp = self.experiment
        aborted = exc_type is not None
        self.end_time = datetime.now()
        if self._feed is not None:
            self._feed.end(aborted)
        try:
            self._writer.close()
        except Exception as e:
            exp.log.error("Writer close failed (%s); file may be incomplete: %s", e, self._path)
        try:
            self.file = exp.storage.finalize(self._path)
        except Exception as e:
            exp.log.error("Storage finalize failed (%s); file remains at %s", e, self._path)
            self.file = FilePointer(uri=str(self._path), backend="local")
        exp._record(
            lambda db: db.record_measurement_end(
                self.id, self.end_time, self.file, aborted,
                writer=self._writer_name, rows=self.rows,
            )
        )
        exp.events.emit(
            "measurement.abort" if aborted else "measurement.end", experiment=exp, measurement=self
        )
        status = "ABORTED" if aborted else "done"
        exp.log.info("Measurement %s %s: %d rows -> %s", self.id, status, self.rows, self.file.uri)

    def _declare_columns(self, first_row_keys) -> None:
        columns = [ColumnSpec(name, unit) for name, _, unit in self._specs]
        known = {c.name for c in columns}
        columns += [ColumnSpec(k) for k in first_row_keys if k not in known]
        names = [c.name for c in columns]
        duplicates = {n for n in names if names.count(n) > 1}
        if duplicates:
            raise ValueError(f"Duplicate column name(s): {', '.join(sorted(duplicates))}")
        self._writer.add_columns(columns)
        self._declared = True
        if self._feed is not None and self._feed.active:
            roles = {name: ("measured" if getter is not None else "axis" if name in self._axes else "column")
                     for name, getter, _ in self._specs}
            self._feed.start([{"name": c.name, "unit": c.unit, "role": roles.get(c.name, "column"),
                               "values": self._axes.get(c.name)} for c in columns])

    def __repr__(self) -> str:
        return f"Measurement(id='{self.id}', name='{self.name}', rows={self.rows})"
