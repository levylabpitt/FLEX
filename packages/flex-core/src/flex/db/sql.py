"""What the SQLite and PostgreSQL stores share: the same tables, one set of statements."""

from __future__ import annotations

import json
from abc import abstractmethod
from datetime import datetime
from typing import Any

from flex.data.storage import FilePointer
from flex.metadata import (
    CellRecord,
    ExperimentRecord,
    InstrumentRecord,
    LogEntryRecord,
    MeasurementRecord,
    MetadataStore,
    MonitorRecord,
    NoteRecord,
)

_EXPERIMENT = ("id", "user", "name", "start_time", "end_time", "station", "host", "flex_version", "config")
_MEASUREMENT = ("id", "experiment_id", "name", "start_time", "end_time", "aborted")
_NOTE = ("experiment_id", "measurement_id", "time", "text")
_CELL = ("experiment_id", "time", "execution_count", "source", "success", "error")
_LOG = ("experiment_id", "time", "level", "logger_name", "message", "exc_text")
_INSTRUMENT = ("experiment_id", "name", "driver", "address", "options", "connected_at")
_MONITOR = ("time", "station", "parameter", "value", "unit")

_TIMES = {"start_time", "end_time", "time", "connected_at"}
_FLAGS = {"aborted", "success"}


def _columns(fields: tuple[str, ...]) -> str:
    return ", ".join('"user"' if f == "user" else f for f in fields)  # a reserved word in PostgreSQL


def _plain(value: Any) -> Any:
    return value.tolist() if hasattr(value, "tolist") else str(value)  # numpy scalars and arrays


class SQLStore(MetadataStore):
    """A store on an SQL database. Statements use ``?`` for parameters."""

    @abstractmethod
    def _run(self, sql: str, params: tuple = ()) -> list[tuple]:
        """Run and commit one statement; its rows, if any."""

    @staticmethod
    def _to_time(value: datetime | None) -> Any:
        return value

    @staticmethod
    def _from_time(value: Any) -> datetime | None:
        return value

    @staticmethod
    def _from_json(value: Any) -> Any:
        return value

    def _encode(self, field: str, value: Any) -> Any:
        if field in _TIMES:
            return self._to_time(value)
        if field in ("config", "options"):
            return json.dumps(value, default=str)
        if field == "value":
            return json.dumps(value, default=_plain)
        return value

    def _decode(self, field: str, value: Any) -> Any:
        if field in _TIMES:
            return self._from_time(value)
        if field in _FLAGS:
            return bool(value)
        if field in ("config", "options", "value"):
            return self._from_json(value)
        return value

    def _insert(self, table: str, fields: tuple[str, ...], record: Any, conflict: str = "") -> None:
        marks = ", ".join("?" * len(fields))
        self._run(f"INSERT INTO {table} ({_columns(fields)}) VALUES ({marks}){conflict}",
                  tuple(self._encode(f, getattr(record, f)) for f in fields))

    def _select(self, kind: type, table: str, fields: tuple[str, ...], tail: str, params: tuple) -> list:
        rows = self._run(f"SELECT {_columns(fields)} FROM {table} {tail}", params)
        return [kind(**{f: self._decode(f, v) for f, v in zip(fields, row, strict=True)}) for row in rows]

    def _of_experiment(self, kind: type, table: str, fields: tuple[str, ...], experiment_id: str) -> list:
        return self._select(kind, table, fields, "WHERE experiment_id = ? ORDER BY id", (experiment_id,))

    # -- writing ----------------------------------------------------------

    def record_experiment_start(self, record: ExperimentRecord) -> None:
        self._insert("flex_experiments", _EXPERIMENT, record,
                     ' ON CONFLICT (id) DO UPDATE SET "user" = excluded."user", name = excluded.name')

    def record_experiment_end(self, experiment_id: str, end_time: datetime) -> None:
        self._run("UPDATE flex_experiments SET end_time = ? WHERE id = ?",
                  (self._to_time(end_time), experiment_id))

    def record_measurement_start(self, record: MeasurementRecord) -> None:
        self._insert("flex_measurements", _MEASUREMENT, record, " ON CONFLICT (id) DO NOTHING")

    def record_measurement_end(
        self,
        measurement_id: str,
        end_time: datetime,
        file: FilePointer | None,
        aborted: bool = False,
        *,
        writer: str | None = None,
        rows: int | None = None,
    ) -> None:
        uri, backend, size = (file.uri, file.backend, file.size) if file else (None, None, None)
        self._run(
            "UPDATE flex_measurements SET end_time = ?, file_uri = ?, file_backend = ?,"
            " file_size = ?, aborted = ?, writer = ?, rows = ? WHERE id = ?",
            (self._to_time(end_time), uri, backend, size, aborted, writer, rows, measurement_id),
        )

    def record_note(self, record: NoteRecord) -> None:
        self._insert("flex_notes", _NOTE, record)

    def record_cell(self, record: CellRecord) -> None:
        self._insert("flex_cells", _CELL, record)

    def record_log(self, record: LogEntryRecord) -> None:
        self._insert("flex_logs", _LOG, record)

    def record_instrument(self, record: InstrumentRecord) -> None:
        self._insert("flex_instruments", _INSTRUMENT, record)

    def record_monitor(self, record: MonitorRecord) -> None:
        self._insert("flex_monitor", _MONITOR, record)

    # -- reading ----------------------------------------------------------

    def get_experiment(self, experiment_id: str) -> ExperimentRecord | None:
        found = self._select(ExperimentRecord, "flex_experiments", _EXPERIMENT, "WHERE id = ?", (experiment_id,))
        return found[0] if found else None

    def list_experiments(self, *, user: str | None = None, limit: int = 50) -> list[ExperimentRecord]:
        where, params = ('WHERE "user" = ? ', (user,)) if user else ("", ())
        return self._select(ExperimentRecord, "flex_experiments", _EXPERIMENT,
                            f"{where}ORDER BY start_time DESC LIMIT ?", (*params, limit))

    def list_measurements(self, experiment_id: str) -> list[MeasurementRecord]:
        fields = (*_MEASUREMENT, "writer", "rows")
        rows = self._run(
            f"SELECT {_columns(fields)}, file_uri, file_backend, file_size FROM flex_measurements"
            " WHERE experiment_id = ? ORDER BY start_time", (experiment_id,))
        return [
            MeasurementRecord(
                **{f: self._decode(f, v) for f, v in zip(fields, row, strict=False)},
                file=FilePointer(uri=row[-3], backend=row[-2] or "local", size=row[-1]) if row[-3] else None,
            )
            for row in rows
        ]

    def list_notes(self, experiment_id: str) -> list[NoteRecord]:
        return self._of_experiment(NoteRecord, "flex_notes", _NOTE, experiment_id)

    def list_cells(self, experiment_id: str) -> list[CellRecord]:
        return self._of_experiment(CellRecord, "flex_cells", _CELL, experiment_id)

    def list_logs(self, experiment_id: str) -> list[LogEntryRecord]:
        return self._of_experiment(LogEntryRecord, "flex_logs", _LOG, experiment_id)

    def list_instruments(self, experiment_id: str) -> list[InstrumentRecord]:
        return self._of_experiment(InstrumentRecord, "flex_instruments", _INSTRUMENT, experiment_id)

    def list_monitor(self, parameter: str | None = None, *, limit: int = 100) -> list[MonitorRecord]:
        where, params = ("WHERE parameter = ? ", (parameter,)) if parameter else ("", ())
        return self._select(MonitorRecord, "flex_monitor", _MONITOR,
                            f"{where}ORDER BY id DESC LIMIT ?", (*params, limit))

    def close(self) -> None:
        self._conn.close()
