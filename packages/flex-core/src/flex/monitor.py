"""Background logging of parameters to the metadata store (``[instruments.*] log``).

The station server reads the listed parameters on a schedule; every value read
arrives here and is written to the ``flex_monitor`` table by one writer thread
that owns the database connection. A database that is down must not cost
data: with a remote database (PostgreSQL), values are kept in a local SQLite
outbox meanwhile and replayed once it is back.
"""

from __future__ import annotations

import contextlib
import queue
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from flex.config import FlexConfig
from flex.log import get_logger
from flex.metadata import MonitorRecord


class MonitorLog:
    def __init__(self, config: FlexConfig, station: str, parameters: set[str]):
        """``parameters``: the full names (``instrument.parameter``) to keep."""
        self.config = config
        self.station = station
        self.parameters = parameters
        self.log = get_logger(f"monitor.{station}")
        self._records: queue.Queue = queue.Queue()
        self._running = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not self.parameters:
            return
        self._running.set()
        self._thread = threading.Thread(target=self._write_records, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running.clear()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def record(self, parameter: str, value: Any, ts: float, unit: str = "") -> None:
        """Queue one value; ignored unless ``parameter`` is being logged."""
        if parameter in self.parameters:
            self._records.put(MonitorRecord(parameter=parameter, value=value, unit=unit,
                                            time=datetime.fromtimestamp(ts), station=self.station))

    def _open_outbox(self):
        """A local SQLite buffer for monitor records when the primary DB is
        remote (Postgres) -- pointless for an already-local sqlite backend."""
        if self.config.db.backend == "sqlite":
            return None
        from flex.db.sqlite import SQLiteStore

        path = Path(self.config.data.root) / "monitor_outbox.db"
        try:
            return SQLiteStore(path=path)
        except Exception as e:
            self.log.warning("Local monitor outbox unavailable (%s)", e)
            return None

    def _drain_outbox(self, outbox, store) -> None:
        """Replay buffered records into the now-reachable primary DB."""
        while True:
            batch = outbox.pop_monitor(limit=500)
            if not batch:
                return
            self.log.info("Replaying %d buffered monitor point(s)", len(batch))
            for i, record in enumerate(batch):
                try:
                    store.record_monitor(record)
                except Exception as e:
                    # put the un-replayed remainder back and try again later
                    for r in batch[i:]:
                        outbox.record_monitor(r)
                    self.log.warning("Outbox replay interrupted (%s); resuming later", e)
                    return

    def _write_records(self) -> None:
        """Single writer thread; owns the DB connection. A failed write reconnects and retries the
        record. While the DB is down, records go to the local outbox (remote DBs only) and are
        replayed once it is back."""
        outbox = self._open_outbox()
        store, pending, retried, down = None, None, False, False
        while self._running.is_set() or pending is not None or not self._records.empty():
            if store is None:
                try:
                    store = self.config.build_db()
                except Exception as e:
                    if not down:
                        self.log.warning("Monitor DB unavailable (%s); buffering locally", e)
                        down = True
                    if pending is not None and outbox is not None:
                        outbox.record_monitor(pending)
                    pending = None
                    self._park_queue(outbox)
                    if not self._running.is_set():
                        break
                    time.sleep(5)
                    continue
                if down:
                    self.log.info("Monitor DB reconnected")
                    down = False
                if outbox is not None:
                    self._drain_outbox(outbox, store)
            if pending is None:
                try:
                    pending = self._records.get(timeout=0.2)
                except queue.Empty:
                    continue
            try:
                store.record_monitor(pending)
                pending, retried = None, False
            except Exception as e:
                if retried:  # failed on a fresh connection too: the record itself is the problem
                    self.log.error("Monitor write for %s dropped: %s", pending.parameter, e)
                    pending, retried = None, False
                    continue
                self.log.warning("Monitor write failed (%s); reconnecting", e)
                retried = True
                with contextlib.suppress(Exception):
                    store.close()
                store = None
        if store is not None:
            store.close()
        if outbox is not None:
            outbox.close()

    def _park_queue(self, outbox) -> None:
        """While the primary DB is down, move anything already queued into
        the durable outbox instead of leaving it only in memory."""
        if outbox is None:
            return
        while True:
            try:
                outbox.record_monitor(self._records.get_nowait())
            except queue.Empty:
                return
