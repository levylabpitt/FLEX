"""The default metadata store: a single SQLite file, zero setup."""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from flex.db.sql import _MONITOR, SQLStore
from flex.log import get_logger
from flex.metadata import MonitorRecord

_SCHEMA = """
CREATE TABLE IF NOT EXISTS flex_experiments (
    id           TEXT PRIMARY KEY,
    user         TEXT NOT NULL,
    name         TEXT DEFAULT '',
    start_time   TEXT,
    end_time     TEXT,
    station      TEXT,
    host         TEXT,
    flex_version TEXT,
    config       TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS flex_measurements (
    id            TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES flex_experiments(id),
    name          TEXT DEFAULT '',
    start_time    TEXT,
    end_time      TEXT,
    aborted       INTEGER DEFAULT 0,
    writer        TEXT,
    rows          INTEGER,
    file_uri      TEXT,
    file_backend  TEXT,
    file_size     INTEGER
);
CREATE TABLE IF NOT EXISTS flex_notes (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_id  TEXT NOT NULL REFERENCES flex_experiments(id),
    measurement_id TEXT,
    time           TEXT,
    text           TEXT
);
CREATE TABLE IF NOT EXISTS flex_cells (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_id   TEXT NOT NULL REFERENCES flex_experiments(id),
    time            TEXT,
    execution_count INTEGER,
    source          TEXT,
    success         INTEGER DEFAULT 1,
    error           TEXT
);
CREATE TABLE IF NOT EXISTS flex_logs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_id TEXT NOT NULL REFERENCES flex_experiments(id),
    time          TEXT,
    level         TEXT,
    logger_name   TEXT,
    message       TEXT,
    exc_text      TEXT
);
CREATE TABLE IF NOT EXISTS flex_instruments (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_id TEXT NOT NULL REFERENCES flex_experiments(id),
    name          TEXT,
    driver        TEXT,
    address       TEXT,
    options       TEXT DEFAULT '{}',
    connected_at  TEXT
);
CREATE TABLE IF NOT EXISTS flex_monitor (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    time      TEXT,
    station   TEXT,
    parameter TEXT,
    value     TEXT,
    unit      TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_flex_monitor ON flex_monitor(parameter, time);
CREATE INDEX IF NOT EXISTS idx_flex_meas_exp ON flex_measurements(experiment_id);
CREATE INDEX IF NOT EXISTS idx_flex_notes_exp ON flex_notes(experiment_id);
CREATE INDEX IF NOT EXISTS idx_flex_cells_exp ON flex_cells(experiment_id);
CREATE INDEX IF NOT EXISTS idx_flex_logs_exp ON flex_logs(experiment_id);
CREATE INDEX IF NOT EXISTS idx_flex_instruments_exp ON flex_instruments(experiment_id);
"""


class SQLiteStore(SQLStore):
    """Metadata in ``{data_root}/flex.db`` (or an explicit ``path``)."""

    def __init__(self, *, path: str | Path | None = None, data_root: str | Path | None = None, **_options: Any):
        if path is None:
            if data_root is None:
                from flex.config import default_data_root

                data_root = default_data_root()
            path = Path(data_root) / "flex.db"
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._open()
        except sqlite3.DatabaseError:
            # transient WAL-recovery race when another process writes
            # concurrently (seen on Windows); one retry clears it
            time.sleep(0.2)
            self._open()
        get_logger("db.sqlite").debug("Open: %s", self.path)

    def _open(self) -> None:
        self._conn = sqlite3.connect(self.path, timeout=10)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def _run(self, sql: str, params: tuple = ()) -> list[tuple]:
        rows = self._conn.execute(sql, params).fetchall()
        self._conn.commit()
        return rows

    @staticmethod
    def _to_time(value: datetime | None) -> str | None:
        return value.isoformat(sep=" ") if value else None

    @staticmethod
    def _from_time(value: str | None) -> datetime | None:
        return datetime.fromisoformat(value) if value else None

    @staticmethod
    def _from_json(value: str | None) -> Any:
        return json.loads(value or "{}")

    def pop_monitor(self, limit: int = 1000) -> list[MonitorRecord]:
        """Remove and return the oldest ``limit`` rows (outbox drain; the caller re-records any
        it fails to replay)."""
        oldest = self._run("SELECT id FROM flex_monitor ORDER BY id LIMIT ?", (limit,))
        if not oldest:
            return []
        upto = "WHERE id <= ?"
        records = self._select(MonitorRecord, "flex_monitor", _MONITOR, f"{upto} ORDER BY id", oldest[-1])
        self._run(f"DELETE FROM flex_monitor {upto}", oldest[-1])
        return records
