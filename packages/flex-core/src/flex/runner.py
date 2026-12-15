"""Run submitted scripts in subprocesses, one at a time, so a run outlives whoever started it.

A script defines ``run(station, **params)``; ``station`` is this PC's station
server. Source, params, log and result of every run are kept under
``<data root>/runs/``; ``run.status``/``run.log`` events go out on port+1.

While it lasts, a run holds a lease on the station: the server refuses writes
from anyone else. The lease is renewed as the run goes and released when it
ends. A run that did not end cleanly (failed, aborted, killed) releases it
with the instruction to put every instrument in its safe state, and a runner
that dies leaves a lease that expires into the same.

Abort drops an ``abort`` file that the child turns into KeyboardInterrupt, so
``finally`` blocks get to run; after a grace period the child is killed. A
file, not a signal: a background process has no console to signal.
"""

from __future__ import annotations

import hashlib
import hmac
import itertools
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import zmq

from flex import livefeed
from flex.log import get_logger
from flex.protocols.zmq import ZMQInstrument

TERMINAL = ("done", "failed", "aborted", "interrupted", "rejected")
_LEASE_TTL = 30.0  # seconds a station stays leased without a renewal

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, name TEXT, status TEXT, entry TEXT, params TEXT,
    source_hash TEXT, started REAL, finished REAL, error TEXT, result TEXT, dir TEXT,
    experiments TEXT, origin TEXT
)
"""
_COLUMNS = ("id", "name", "status", "entry", "params", "source_hash", "started", "finished",
            "error", "result", "dir", "experiments", "origin")

#: The child's environment: the run it belongs to, and where to note the experiments it starts.
RUN_ID_ENV, RUN_DIR_ENV = "FLEX_RUN_ID", "FLEX_RUN_DIR"
TOKEN_ENV = "FLEX_STATION_TOKEN"


def _new_id() -> str:
    return datetime.now().strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(2)


def note_experiment(experiment_id: str) -> str | None:
    """Called by an Experiment as it starts: inside a run, tie the two records
    together. Returns the run id, or None outside a run."""
    run_id, run_dir = os.environ.get(RUN_ID_ENV), os.environ.get(RUN_DIR_ENV)
    if run_id and run_dir:
        with open(Path(run_dir) / "experiments", "a", encoding="utf-8") as f:
            f.write(experiment_id + "\n")
    return run_id or None


class RunServer:
    def __init__(self, station: str, *, root: Path | str, port: int | None = None,
                 abort_grace: float = 10.0, call_timeout: float = 120.0, token: str = "",
                 approval: tuple[str, ...] | list[str] = (), config: str | Path | None = None):
        """``station``: address of the station server the runs control. ``token``: the
        ``[server] token`` shared by that server and this runner. ``approval``: the
        origins (``"mcp"``) whose runs wait for a person's approval before they start."""
        self.station = station
        self.approval = tuple(approval)
        #: the flex.toml the scripts' own Experiments load, so that their records and data
        #: land where this station's do (`flex serve --config ...`)
        self.config = str(config) if config else ""
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.abort_grace = abort_grace
        self.call_timeout = call_timeout
        self.token = token
        bind = "tcp://*" if token else "tcp://127.0.0.1"  # no token: this PC only
        self.log = get_logger("runner")
        self._db = sqlite3.connect(self.root / "runs.db", check_same_thread=False)
        self._db.execute(_SCHEMA)
        have = {row[1] for row in self._db.execute("PRAGMA table_info(runs)")}
        for column in ("experiments", "origin"):  # a runs.db from an earlier version
            if column not in have:
                self._db.execute(f"ALTER TABLE runs ADD COLUMN {column} TEXT")
        # a previous server died mid-run: the child may be gone, the record is not trustworthy
        self._db.execute("UPDATE runs SET status = 'interrupted', finished = ? WHERE status = 'running'", (time.time(),))
        self._db.commit()

        context = zmq.Context.instance()
        self._router = context.socket(zmq.ROUTER)
        self._pub = context.socket(zmq.PUB)
        for s in (self._router, self._pub):
            s.setsockopt(zmq.LINGER, 0)
        if port is None:
            self.port = self._router.bind_to_random_port(bind)
            self.pub_port = self._pub.bind_to_random_port(bind)
        else:
            self.port, self.pub_port = port, port + 1
            self._router.bind(f"{bind}:{self.port}")
            self._pub.bind(f"{bind}:{self.pub_port}")

        self._seq = itertools.count()
        self._active: dict[str, Any] | None = None
        self._recent: dict[str, livefeed.RunData] = {}  # the last runs' measurements, kept after they end
        self._running = False
        self._thread: threading.Thread | None = None

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        self.log.info("Runner on port %d (events on %d)", self.port, self.pub_port)

    def stop(self) -> None:
        self._running = False
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
        if self._active:  # don't leave a script driving hardware with nobody watching
            self._abort_active()
            deadline = time.monotonic() + self.abort_grace + 2
            while self._active and time.monotonic() < deadline:
                self._tick()
                time.sleep(0.05)
        self._router.close(linger=0)
        self._pub.close(linger=0)
        self._db.close()

    def _loop(self) -> None:
        while self._running:
            if self._router.poll(100):
                identity, _, payload = self._router.recv_multipart()
                self._router.send_multipart([identity, b"", self._handle(payload)])
            self._tick()

    def active(self) -> dict[str, str] | None:
        """The run in progress, as ``{"id", "name"}``."""
        a = self._active
        return {"id": a["id"], "name": a["name"]} if a else None

    # -- requests ----------------------------------------------------------

    def _handle(self, payload: bytes) -> bytes:
        req_id = None
        try:
            request = json.loads(payload)
            req_id = request.get("id")
            method, params = request.get("method"), request.get("params") or {}
            if method != "ACK" and self.token and not hmac.compare_digest(
                    str(params.get("auth", "")), self.token):
                return self._error(req_id, -32001, "Unauthorized: wrong or missing runner token")
            if method == "ACK":
                result: Any = "ACK"
            elif method == "submit":
                result = self._submit(params)
            elif method == "runs":
                result = self._list(int(params.get("limit", 20)))
            elif method == "run":
                result = self._get(params["id"], int(params.get("since", 0)))
            elif method == "data":
                result = self._data(params["id"], str(params.get("measurement") or ""),
                                    int(params.get("since", 0)), int(params.get("limit", 100_000)))
            elif method == "abort":
                result = self._abort(params.get("id"))
            elif method == "approve":
                result = self._approve(params["id"])
            elif method == "reject":
                result = self._reject(params["id"], str(params.get("reason") or ""))
            else:
                return self._error(req_id, -32601, f"Unknown method '{method}'")
            return json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}).encode()
        except Exception as e:
            return self._error(req_id, -32000, str(e))

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> bytes:
        return json.dumps({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}).encode()

    def _submit(self, p: dict) -> dict:
        source, entry = p["source"], p.get("entry") or "run"
        compile(source, "<submitted script>", "exec")  # fail fast on syntax errors
        origin = str(p.get("origin") or "")
        held = origin in self.approval
        if not held and self._active:
            raise RuntimeError(f"Busy: run {self._active['id']} is still running")
        run_id = _new_id()
        run_dir = self.root / run_id
        run_dir.mkdir()
        (run_dir / "script.py").write_text(source, encoding="utf-8")
        self._db.execute(
            "INSERT INTO runs (id, name, status, entry, params, source_hash, started, dir, origin) "
            "VALUES (?, ?, 'pending', ?, ?, ?, ?, ?, ?)",
            (run_id, p.get("name") or "", entry, json.dumps(p.get("params") or {}),
             hashlib.sha256(source.encode()).hexdigest()[:16], time.time(), str(run_dir), origin),
        )
        self._db.commit()
        if held:  # it starts when a person approves it
            self.log.info("Run %s from %s is waiting for approval", run_id, origin)
            self._publish("run.status", run=run_id, status="pending")
            return self._record(run_id)
        try:
            self._start(run_id)
        except Exception:  # nothing ran: leave no trace of it
            self._db.execute("DELETE FROM runs WHERE id = ?", (run_id,))
            self._db.commit()
            shutil.rmtree(run_dir, ignore_errors=True)
            raise
        return self._record(run_id)

    def _start(self, run_id: str) -> None:
        """Take the station and start a submitted run's process."""
        if self._active:
            raise RuntimeError(f"Busy: run {self._active['id']} is still running")
        rec = self._record(run_id)
        run_dir = Path(rec["dir"])
        token = secrets.token_hex(8)
        lease = self._take_lease(run_id, token)
        try:
            (run_dir / "run.json").write_text(
                json.dumps({"entry": rec["entry"], "params": rec["params"], "station": self.station,
                            "call_timeout": self.call_timeout, "lease": token}),
                encoding="utf-8")
            with open(run_dir / "run.log", "wb") as logfile:
                proc = subprocess.Popen(
                    [sys.executable, "-m", "flex.runchild", str(run_dir)], stdout=logfile,
                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8",
                         RUN_ID_ENV: run_id, RUN_DIR_ENV: str(run_dir),
                         TOKEN_ENV: self.token,  # not written to the run folder
                         **({"FLEX_CONFIG": self.config} if self.config else {})},
                )
        except Exception:
            self._drop_lease(lease, token, safe=False)  # nothing ran
            raise
        self._db.execute("UPDATE runs SET status = 'running', started = ? WHERE id = ?",
                         (time.time(), run_id))
        self._db.commit()
        self._active = {"id": run_id, "name": rec["name"], "proc": proc, "dir": run_dir,
                        "offset": 0, "partial": b"", "data": livefeed.RunData(run_dir / livefeed.FILE),
                        "aborting": False, "kill_at": 0.0, "lease": lease, "token": token,
                        "renew_at": time.monotonic() + _LEASE_TTL / 3}
        self.log.info("Run %s started (%s)", run_id, rec["name"] or rec["entry"])
        self._publish("run.status", run=run_id, status="running")

    # -- approval --------------------------------------------------------------
    # Runs from the origins in ``approval`` wait as "pending" until a person approves
    # them. The runner cannot tell a person from a program: what it guarantees is that
    # such a run does not start by being submitted, only by a separate request.

    def _waiting(self, run_id: str) -> dict:
        rec = self._record(run_id)
        if rec["status"] != "pending":
            raise RuntimeError(f"Run {run_id} is {rec['status']}, not waiting for approval")
        return rec

    def _approve(self, run_id: str) -> dict:
        self._waiting(run_id)
        self._start(run_id)
        return self._record(run_id)

    def _reject(self, run_id: str, reason: str = "") -> dict:
        self._waiting(run_id)
        self._db.execute("UPDATE runs SET status = 'rejected', finished = ?, error = ? WHERE id = ?",
                         (time.time(), reason or "rejected", run_id))
        self._db.commit()
        self.log.info("Run %s rejected", run_id)
        self._publish("run.status", run=run_id, status="rejected")
        return self._record(run_id)

    def pending(self) -> int:
        """How many runs are waiting for approval."""
        return self._db.execute("SELECT COUNT(*) FROM runs WHERE status = 'pending'").fetchone()[0]

    # -- the station lease ---------------------------------------------------

    def _lease_call(self, link: ZMQInstrument, method: str, **params: Any) -> Any:
        return link.call(method, {**params, "client": "runner",
                                  **({"auth": self.token} if self.token else {})})

    def _take_lease(self, run_id: str, token: str) -> ZMQInstrument:
        link = None
        try:
            link = ZMQInstrument("lease", self.station, timeout=3.0)
            self._lease_call(link, "leaseAcquire", holder=run_id, token=token, ttl=_LEASE_TTL)
        except Exception as e:
            if link is not None:
                link.close()
            raise RuntimeError(f"Cannot start: {e}") from None
        return link

    def _drop_lease(self, link: ZMQInstrument, token: str, *, safe: bool) -> None:
        try:
            self._lease_call(link, "leaseRelease", token=token, safe=safe)
        except Exception as e:
            self.log.warning("Could not release the station lease (it will expire, and the "
                             "station will be made safe): %s", e)
        link.close()

    def _abort(self, run_id: str | None) -> dict:
        if not self._active or (run_id and run_id != self._active["id"]):
            raise RuntimeError(f"Run {run_id} is not running" if run_id else "No run is running")
        self._abort_active()
        return {"id": self._active["id"], "status": "aborting"}

    def _abort_active(self) -> None:
        a = self._active
        if not a or a["aborting"]:
            return
        a["aborting"] = True
        a["kill_at"] = time.monotonic() + self.abort_grace
        (a["dir"] / "abort").touch()
        self.log.info("Aborting run %s", a["id"])

    # -- records -----------------------------------------------------------

    def _record(self, run_id: str) -> dict:
        row = self._db.execute(f"SELECT {', '.join(_COLUMNS)} FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(f"No run '{run_id}'")
        rec = dict(zip(_COLUMNS, row, strict=True))
        rec["params"] = json.loads(rec["params"] or "{}")
        rec["result"] = json.loads(rec["result"]) if rec["result"] else None
        rec["experiments"] = json.loads(rec["experiments"]) if rec["experiments"] else []
        return rec

    def _list(self, limit: int) -> list[dict]:
        ids = [r[0] for r in self._db.execute("SELECT id FROM runs ORDER BY started DESC LIMIT ?", (limit,))]
        return [self._record(i) for i in ids]

    def _get(self, run_id: str, since: int) -> dict:
        rec = self._record(run_id)
        path = Path(rec["dir"]) / "run.log"
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.exists() else []
        script = Path(rec["dir"]) / "script.py"
        rec.update(lines=len(lines), log=lines[since:],
                   script=script.read_text(encoding="utf-8") if script.exists() else "")
        return rec

    def _data(self, run_id: str, measurement: str, since: int, limit: int) -> dict:
        """The measurements a run recorded, as its script handed them over (see
        :mod:`flex.livefeed`): every one's outline, and the rows of one from ``since`` on."""
        if self._active and self._active["id"] == run_id:
            data = self._active["data"]
        elif run_id in self._recent:
            data = self._recent[run_id]
        else:  # an older run: read its finished file once
            data = livefeed.RunData(Path(self._record(run_id)["dir"]) / livefeed.FILE)
            data.update()
        return data.view(measurement, since, limit)

    # -- supervising the active run -----------------------------------------

    def _tick(self) -> None:
        a = self._active
        if not a:
            return
        self._tail(a)
        a["data"].update()
        rc = a["proc"].poll()
        if rc is None:
            if a["aborting"] and time.monotonic() > a["kill_at"]:
                a["proc"].kill()
            if time.monotonic() > a["renew_at"]:
                a["renew_at"] = time.monotonic() + _LEASE_TTL / 3
                try:
                    self._lease_call(a["lease"], "leaseAcquire", holder=a["id"], token=a["token"],
                                     ttl=_LEASE_TTL)
                except Exception as e:
                    self.log.warning("Could not renew the station lease: %s", e)
            return
        clean = rc == 0 and not a["aborting"]
        self._drop_lease(a["lease"], a["token"], safe=not clean)
        self._tail(a, final=True)
        a["data"].update()
        self._recent[a["id"]] = a["data"]
        while len(self._recent) > 3:
            del self._recent[next(iter(self._recent))]
        error, result = None, None
        outcome = a["dir"] / "result.json"
        if outcome.exists():
            data = json.loads(outcome.read_text(encoding="utf-8"))
            error, result = data.get("error"), data.get("result")
        if a["aborting"] or rc == 130:
            status = "aborted"
        elif rc == 0:
            status = "done"
        else:
            status = "failed"
            error = error or f"exited with code {rc}"
        noted = a["dir"] / "experiments"
        experiments = noted.read_text(encoding="utf-8").split() if noted.exists() else []
        self._db.execute(
            "UPDATE runs SET status = ?, finished = ?, error = ?, result = ?, experiments = ? WHERE id = ?",
            (status, time.time(), error, json.dumps(result) if result is not None else None,
             json.dumps(experiments), a["id"]))
        self._db.commit()
        self.log.info("Run %s %s", a["id"], status)
        self._active = None
        self._publish("run.status", run=a["id"], status=status, error=error)

    def _tail(self, a: dict, final: bool = False) -> None:
        with open(a["dir"] / "run.log", "rb") as f:
            f.seek(a["offset"])
            chunk = f.read()
        a["offset"] += len(chunk)
        *lines, a["partial"] = (a["partial"] + chunk).split(b"\n")
        if final and a["partial"]:
            lines.append(a["partial"])
            a["partial"] = b""
        for line in lines:
            self._publish("run.log", run=a["id"], line=line.decode("utf-8", "replace").rstrip("\r"))

    def _publish(self, event: str, **payload: Any) -> None:
        payload.update(seq=next(self._seq), event=event)
        self._pub.send_multipart([event.encode(), json.dumps(payload).encode()])


class RunClient:
    """Submit and watch runs on a :class:`RunServer`."""

    def __init__(self, address: str, *, timeout: float = 5.0, token: str = ""):
        self._link = ZMQInstrument("runner", address, timeout=timeout)
        self._token = token
        parts = urlsplit(address)
        self._pub_address = f"tcp://{parts.hostname or 'localhost'}:{(parts.port or 0) + 1}"

    def _call(self, method: str, **params):
        return self._link.call(method, {**params, "auth": self._token})

    def submit(self, source: str, *, entry: str = "run", params: dict | None = None, name: str = "",
               origin: str = "") -> dict:
        """Run ``entry(station, **params)`` from the script text ``source``. A run whose
        ``origin`` needs approval comes back ``pending`` and starts when it is approved."""
        return self._call("submit", source=source, entry=entry, params=params or {}, name=name,
                          origin=origin)

    def approve(self, run_id: str) -> dict:
        """Start a run that is waiting for approval."""
        return self._call("approve", id=run_id)

    def reject(self, run_id: str, reason: str = "") -> dict:
        """Refuse a run that is waiting for approval; it never starts."""
        return self._call("reject", id=run_id, reason=reason)

    def runs(self, limit: int = 20) -> list[dict]:
        return self._call("runs", limit=limit)

    def run(self, run_id: str, since: int = 0) -> dict:
        """The run record, plus its log lines after line ``since``."""
        return self._call("run", id=run_id, since=since)

    def data(self, run_id: str, measurement: str = "", since: int = 0, limit: int = 100_000) -> dict:
        """The run's measurements and the rows of one (the latest unless named) from row ``since``."""
        return self._call("data", id=run_id, measurement=measurement, since=since, limit=limit)

    def abort(self, run_id: str | None = None) -> dict:
        return self._call("abort", id=run_id)

    def wait(self, run_id: str, *, poll: float = 0.5, on_log=None) -> dict:
        """Block until the run finishes, passing new log lines to ``on_log``.
        Returns the final record with the complete log."""
        seen = 0
        while True:
            rec = self.run(run_id, seen)
            seen = rec["lines"]
            for line in rec["log"]:
                if on_log:
                    on_log(line)
            if rec["status"] in TERMINAL:
                return self.run(run_id)
            time.sleep(poll)

    def subscribe(self, fn, events: tuple[str, ...] = ("run.status", "run.log")):
        """Stream run events to ``fn(payload_dict)`` on a background thread."""
        from flex.client import Subscription

        return Subscription(self._pub_address, fn, events)

    def close(self) -> None:
        self._link.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
