"""PostgreSQL metadata store (``[db] backend = "postgres"``, ``dsn = ...``). Tables are
``flex_``-prefixed, so they coexist with the lab's legacy ``exp``/``meas``/``cell_log`` tables."""

from __future__ import annotations

from typing import Any

import psycopg

from flex.db.sql import SQLStore
from flex.log import get_logger

_SCHEMA = """
CREATE TABLE IF NOT EXISTS flex_experiments (
    id           TEXT PRIMARY KEY,
    "user"       TEXT NOT NULL,
    name         TEXT DEFAULT '',
    start_time   TIMESTAMP,
    end_time     TIMESTAMP,
    station      TEXT,
    host         TEXT,
    flex_version TEXT,
    config       JSONB DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS flex_measurements (
    id            TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES flex_experiments(id),
    name          TEXT DEFAULT '',
    start_time    TIMESTAMP,
    end_time      TIMESTAMP,
    aborted       BOOLEAN DEFAULT FALSE,
    writer        TEXT,
    rows          INTEGER,
    file_uri      TEXT,
    file_backend  TEXT,
    file_size     BIGINT
);
CREATE TABLE IF NOT EXISTS flex_notes (
    id             BIGSERIAL PRIMARY KEY,
    experiment_id  TEXT NOT NULL REFERENCES flex_experiments(id),
    measurement_id TEXT,
    time           TIMESTAMP,
    text           TEXT
);
CREATE TABLE IF NOT EXISTS flex_cells (
    id              BIGSERIAL PRIMARY KEY,
    experiment_id   TEXT NOT NULL REFERENCES flex_experiments(id),
    time            TIMESTAMP,
    execution_count INTEGER,
    source          TEXT,
    success         BOOLEAN DEFAULT TRUE,
    error           TEXT
);
CREATE TABLE IF NOT EXISTS flex_logs (
    id            BIGSERIAL PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES flex_experiments(id),
    time          TIMESTAMP,
    level         TEXT,
    logger_name   TEXT,
    message       TEXT,
    exc_text      TEXT
);
CREATE TABLE IF NOT EXISTS flex_instruments (
    id            BIGSERIAL PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES flex_experiments(id),
    name          TEXT,
    driver        TEXT,
    address       TEXT,
    options       JSONB DEFAULT '{}',
    connected_at  TIMESTAMP
);
CREATE TABLE IF NOT EXISTS flex_monitor (
    id        BIGSERIAL PRIMARY KEY,
    time      TIMESTAMP,
    station   TEXT,
    parameter TEXT,
    value     JSONB,
    unit      TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_flex_monitor ON flex_monitor(parameter, time);
CREATE INDEX IF NOT EXISTS idx_flex_meas_exp ON flex_measurements(experiment_id);
CREATE INDEX IF NOT EXISTS idx_flex_notes_exp ON flex_notes(experiment_id);
CREATE INDEX IF NOT EXISTS idx_flex_cells_exp ON flex_cells(experiment_id);
CREATE INDEX IF NOT EXISTS idx_flex_logs_exp ON flex_logs(experiment_id);
CREATE INDEX IF NOT EXISTS idx_flex_instruments_exp ON flex_instruments(experiment_id);
"""


class PostgresStore(SQLStore):
    def __init__(self, *, dsn: str, **_options: Any):
        self._dsn = dsn
        self._conn = psycopg.connect(dsn, autocommit=True)
        with self._conn.cursor() as cur:
            cur.execute(_SCHEMA)
        get_logger("db.postgres").debug("Connected: %s", self._conn.info.host)

    def _run(self, sql: str, params: tuple = ()) -> list[tuple]:
        """Run one statement, reconnecting once if the connection dropped."""
        sql = sql.replace("?", "%s")
        for attempt in (0, 1):
            try:
                with self._conn.cursor() as cur:
                    cur.execute(sql, params)
                    return cur.fetchall() if cur.description else []
            except psycopg.OperationalError:
                if attempt:
                    raise
                self._conn = psycopg.connect(self._dsn, autocommit=True)
