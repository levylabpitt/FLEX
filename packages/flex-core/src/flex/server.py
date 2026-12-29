"""Host a Station over ZMQ: JSON-RPC requests plus a PUB event stream.

The server is the one process that holds this PC's instruments. It speaks the
LevyLab Instrument-Framework dialect (``ACK`` / ``IDN`` / ``HELP``), so any IF
client, :class:`flex.protocols.ZMQInstrument` included, can talk to it.

Station methods
    ``describe``, ``snapshot``, ``safe``, ``leaseAcquire``, ``leaseRelease``,
    ``release`` / ``acquire`` (an instrument, for another program to use)
Instrument methods
    ``get`` / ``set`` (parameters) and ``call`` (the driver's operations)

Five rules hold for every request, whoever sends it:

1. **Access.** Without ``[server] token`` the server listens on this PC only.
   With one it listens on the network and every request except ``ACK`` must
   carry the token.
2. **One command at a time per instrument.** Each instrument has a worker
   thread; different instruments run concurrently, commands to one queue.
3. **Limits.** Values pass the driver's and the station's limits before they
   reach the hardware (see :mod:`flex.instrument.rules`); a client can only
   call the operations the driver declares, never its raw transport.
4. **Lease.** While a run holds the station (see :mod:`flex.runner`), writes
   from anyone else are refused; reads stay open. A lease that ends badly
   (the run failed, was aborted, or stopped renewing) puts every instrument
   in its safe state. ``safe`` itself is never refused: it is the stop button.
5. **Composites own their parts.** An instrument that is part of a composite
   (``uses`` in flex.toml) can be read by anyone but only changed through the
   composite. A composite and its parts share one worker, so the composite's
   multi-step operations are never interleaved with other commands to them.

Released instruments: ``release`` closes an instrument (and its parts) on its
worker, so that another program on this PC can open the hardware; requests to
it are refused until ``acquire`` connects it again from flex.toml. Both are
refused while a run holds the lease, like any write.

Events are published as ``[event, json]`` with a sequence number:
``parameter.update``, ``instrument.call`` (every write made through ``call``),
``instrument.safe``, ``instrument.released`` and ``instrument.acquired``.

The server also keeps a list of the clients it has heard from recently: the
PC each request came from, the label the client gave itself, and when it was
last heard. ``describe`` returns it. ZMQ does not tell a server when a client
goes away, so this is "recently active", not "connected".
"""

from __future__ import annotations

import hmac
import itertools
import json
import queue
import threading
import time
from typing import Any

import zmq

from flex import __version__ as flex_version
from flex.instrument import rules
from flex.log import get_logger
from flex.monitor import MonitorLog
from flex.station import Station

_METHODS = ("ACK", "IDN", "HELP", "describe", "snapshot", "safe", "get", "set", "call",
            "leaseAcquire", "leaseRelease", "release", "acquire")

#: seconds a client stays listed after its last request
CLIENT_WINDOW = 600.0

_POLL = object()  # worker queue marker: a scheduled monitor read
_SAFE = object()  # worker queue marker: put the instrument in its safe state
_OWN = ("release", "acquire")  # station methods run on the instrument's worker
_UNKNOWN = object()


def _jsonable(obj: Any) -> Any:
    if hasattr(obj, "tolist"):  # numpy arrays and scalars
        return obj.tolist()
    return str(obj)


class StationServer:
    def __init__(self, station: Station, *, port: int | None = None, token: str | None = None,
                 monitor: dict[str, tuple[list[str], float]] | None = None):
        """``port`` None binds random ports (tests). ``token`` defaults to the
        config's ``[server] token``. ``monitor``: instrument -> (parameters,
        interval s); defaults to the config's ``log``/``log_interval``."""
        self.station = station
        self.token = station.config.server.token if token is None else token
        self.log = get_logger(f"server.{station.name}")
        if monitor is None:
            monitor = {
                name: (spec.log, spec.log_interval)
                for name, spec in station.config.instruments.items()
                if spec.log and name in station.instruments
            }
        self.monitor = monitor
        self._monitor_log = MonitorLog(
            station.config, station.name,
            {f"{inst}.{p}" for inst, (params, _) in monitor.items() for p in params},
        )
        self._schedulers: list[threading.Thread] = []
        #: the operations a client may call, per instrument
        self._callable = {name: set(inst.methods()) for name, inst in station.instruments.items()}

        bind = "tcp://*" if self.token else "tcp://127.0.0.1"  # no token: this PC only
        self._context = zmq.Context.instance()
        self._router = self._context.socket(zmq.ROUTER)
        self._pub = self._context.socket(zmq.PUB)
        for s in (self._router, self._pub):
            s.setsockopt(zmq.LINGER, 0)
        if port is None:
            self.port = self._router.bind_to_random_port(bind)
            self.pub_port = self._pub.bind_to_random_port(bind)
        else:
            self.port, self.pub_port = port, port + 1
            self._router.bind(f"{bind}:{self.port}")
            self._pub.bind(f"{bind}:{self.pub_port}")

        self._replies: queue.Queue = queue.Queue()
        self._events: queue.Queue = queue.Queue()
        self._seq = itertools.count()
        self._running = False
        self._thread: threading.Thread | None = None
        #: instrument -> its worker (thread, queue); a composite and its parts share one
        self._workers: dict[str, tuple[threading.Thread, queue.Queue]] = {}
        # worker threads nudge the main loop through an inproc socket, so
        # replies and events flush immediately instead of on the next poll tick
        self._wake_addr = f"inproc://flex-wake-{id(self)}"
        self._waker = self._context.socket(zmq.PULL)
        self._waker.bind(self._wake_addr)
        self._local = threading.local()
        self._lease: dict | None = None  # {"holder", "token", "expires"}: a run owns the station
        self._clients: dict[bytes, dict[str, Any]] = {}  # socket identity -> who and when
        station.events.subscribe("parameter.update", self._on_parameter, name="server")

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        """Serve on a background thread."""
        self._running = True
        for name in self.station.order():
            self._worker_for(name)
        self._schedulers = [
            threading.Thread(target=self._schedule, args=(name, params, interval), daemon=True)
            for name, (params, interval) in self.monitor.items()
        ]
        for t in self._schedulers:
            t.start()
        self._monitor_log.start()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        scope = "the network, token required" if self.token else "this PC only"
        self.log.info("Serving '%s' on port %d (events on %d) to %s",
                      self.station.name, self.port, self.pub_port, scope)

    def _worker_for(self, name: str) -> tuple[threading.Thread, queue.Queue]:
        """The worker of ``name``: its composite's, made when first needed."""
        top = self.station.owner(name) or name
        if top not in self._workers:
            q: queue.Queue = queue.Queue()
            worker = threading.Thread(target=self._work, args=(q,), daemon=True, name=f"flex-{top}")
            worker.start()
            self._workers[top] = (worker, q)
        self._workers[name] = self._workers[top]
        return self._workers[name]

    def stop(self) -> None:
        self._running = False
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
        workers = {id(w): w for w in self._workers.values()}.values()
        for _worker, q in workers:
            q.put(None)
        for worker, _q in workers:
            worker.join(timeout=2)
        for t in self._schedulers:
            t.join(timeout=2)
        self._monitor_log.stop()
        self._router.close(linger=0)
        self._pub.close(linger=0)
        self._waker.close(linger=0)

    # -- main loop ---------------------------------------------------------

    def _loop(self) -> None:
        poller = zmq.Poller()
        poller.register(self._router, zmq.POLLIN)
        poller.register(self._waker, zmq.POLLIN)
        while self._running:
            ready = dict(poller.poll(100))
            if ready.get(self._waker):
                while True:
                    try:
                        self._waker.recv(zmq.DONTWAIT)
                    except zmq.Again:
                        break
            if ready.get(self._router):
                frames = self._router.recv_multipart(copy=False)
                self._dispatch(frames[0].bytes, frames[-1].bytes, self._peer(frames[-1]))
            self._lease_now()  # an abandoned lease must expire even if nobody asks
            self._flush()
        self._flush()

    def _wake(self) -> None:
        sock = getattr(self._local, "wake", None)
        if sock is None:
            sock = self._local.wake = self._context.socket(zmq.PUSH)
            sock.setsockopt(zmq.LINGER, 0)
            sock.connect(self._wake_addr)
        try:
            sock.send(b"", zmq.DONTWAIT)
        except zmq.Again:
            pass  # a wake-up is already pending

    def _flush(self) -> None:
        while True:
            try:
                identity, payload = self._replies.get_nowait()
            except queue.Empty:
                break
            self._router.send_multipart([identity, b"", payload])
        while True:
            try:
                event, payload = self._events.get_nowait()
            except queue.Empty:
                break
            self._pub.send_multipart([event.encode(), payload])

    @staticmethod
    def _peer(frame: zmq.Frame) -> str:
        """The address the request came from, where the transport knows it."""
        try:
            return frame.get("Peer-Address") or ""
        except Exception:
            return ""

    def _note_client(self, identity: bytes, peer: str, label: Any) -> None:
        now = time.time()
        client = self._clients.get(identity)
        if client is None:
            if len(self._clients) > 500:  # never grows without bound
                self._forget_clients(now)
            client = self._clients[identity] = {"address": peer, "client": "", "since": now,
                                                "requests": 0}
        client["last"] = now
        client["requests"] += 1
        if label:
            client["client"] = str(label)[:80]

    def _forget_clients(self, now: float) -> None:
        for identity in [i for i, c in self._clients.items() if now - c["last"] > CLIENT_WINDOW]:
            del self._clients[identity]

    def _dispatch(self, identity: bytes, payload: bytes, peer: str = "") -> None:
        try:
            request = json.loads(payload)
            req_id, method = request.get("id"), request.get("method")
            params = request.get("params") or {}
            if not isinstance(params, dict):
                raise TypeError
        except Exception:
            self._replies.put((identity, self._error(None, -32700, "Parse error")))
            return
        if self.token and method != "ACK" and not hmac.compare_digest(
                str(params.get("auth", "")), self.token):
            self._replies.put(
                (identity, self._error(req_id, -32001, "Unauthorized: wrong or missing station token")))
            return
        if method != "ACK":  # a ping needs no token and says nothing about who is using the station
            self._note_client(identity, peer, params.get("client"))
        if method in ("get", "set", "call"):
            refusal = self._refuse(method, params)
            if refusal:
                self._replies.put((identity, self._error(req_id, *refusal)))
            else:
                self._workers[params["instrument"]][1].put((identity, request))
            return
        if method in _OWN:
            refusal = self._refuse_own(method, params)
            if refusal:
                self._replies.put((identity, self._error(req_id, *refusal)))
            else:
                self._worker_for(params["instrument"])[1].put((identity, request))
            return
        try:
            result = self._station_method(method, params)
        except Exception as e:
            self._replies.put((identity, self._error(req_id, -32000, str(e))))
            return
        if result is _UNKNOWN:
            self._replies.put((identity, self._error(req_id, -32601, f"Unknown method '{method}'")))
        else:
            self._replies.put((identity, self._reply(req_id, result)))

    def _released_as(self, name: str) -> str | None:
        """The released instrument ``name`` was released with (itself, or its composite)."""
        for top, entry in self.station.released.items():
            if name in entry["names"]:
                return top
        return None

    def _refuse_own(self, method: str, params: dict) -> tuple[int, str] | None:
        """(code, message) if a release or acquire may not run, else None."""
        name = params.get("instrument")
        known = set(self.station.instruments) | set(self.station.released) | set(self.station.failed)
        if name not in known:
            have = ", ".join(sorted(known)) or "none"
            return -32602, f"No instrument '{name}' (station: {have})"
        lease = self._lease_now()
        if lease and params.get("lease") != lease["token"]:
            return -32002, f"{name} cannot be {method}d: the station is in use by {lease['holder']}"
        return None

    def _refuse(self, method: str, params: dict) -> tuple[int, str] | None:
        """(code, message) if an instrument request may not run, else None."""
        name = params.get("instrument")
        released = self._released_as(name) if isinstance(name, str) else None
        if released:
            via = "" if released == name else f" with {released}"
            return -32004, (f"{name} is released from FLEX{via}, for another program to use. "
                            f"Acquire {released} again in the dashboard (Setup, Station) first.")
        if name not in self._workers or name not in self.station.instruments:
            have = ", ".join(self._workers) or "none"
            return -32602, f"No instrument '{name}' (loaded: {have})"
        inst = self.station.instruments[name]
        if method == "call":
            operation = str(params.get("method", ""))
            if operation not in self._callable[name]:
                return -32601, f"{name} has no operation '{operation}'"
            reading = rules.is_read(inst, operation)
        else:
            reading = method == "get"
        if not reading:
            owner = self.station.owner(name)
            if owner:
                return -32003, f"{name} is part of {owner}: change it through {owner}"
        lease = self._lease_now()
        if lease and not reading and params.get("lease") != lease["token"]:
            return -32002, f"{name} is in use by {lease['holder']}"
        return None

    # -- station methods ---------------------------------------------------

    def _lease_now(self) -> dict | None:
        """The current lease. One that was not renewed in time is dropped here,
        and the station made safe: its holder is gone without cleaning up."""
        if self._lease and time.monotonic() > self._lease["expires"]:
            self.log.warning("Lease of %s expired without release; making the station safe",
                             self._lease["holder"])
            self._lease = None
            self._make_safe()
            self._tell_lease(None)
        return self._lease

    def _tell_lease(self, holder: str | None, ttl: float = 30.0) -> None:
        """Pass the lease on to instruments served by another program (flex.remote): while
        a run holds this station it holds theirs too. Off the workers, so a long command
        to the instrument never delays a renewal."""
        for name, inst in self.station.instruments.items():
            if getattr(type(inst), "follow_lease", None) is not None:
                threading.Thread(target=self._follow, args=(name, inst, holder, ttl),
                                 name=f"lease-{name}", daemon=True).start()

    def _follow(self, name: str, inst: Any, holder: str | None, ttl: float) -> None:
        try:
            inst.follow_lease(holder, ttl)
        except Exception as e:
            self.log.warning("%s could not %s the run lease: %s", name,
                             "take" if holder else "let go of", e)

    def _make_safe(self, only: str | None = None) -> list[str]:
        """Queue the safe state: a composite before its parts, which share its worker,
        so they are made safe in that order."""
        names = self.station.parts(only) if only else self.station.order()
        for name in names:
            self._workers[name][1].put((_SAFE, name))
        return names

    def _station_method(self, method: str, params: dict) -> Any:
        if method == "ACK":
            return "ACK"
        if method == "IDN":
            return {"Manufacturer": "FLEX", "Model": "Station", "Serial Number": self.station.name,
                    "Firmware": flex_version}
        if method == "HELP":
            return list(_METHODS)
        if method == "snapshot":
            return self.station.snapshot(read=bool(params.get("read")))
        if method == "describe":
            return self._describe(bool(params.get("methods")))
        if method == "safe":
            only = params.get("instrument")
            if only and self._released_as(only):
                return []  # closed: another program has it
            if only and (only not in self._workers or only not in self.station.instruments):
                raise KeyError(f"No instrument '{only}'")
            return self._make_safe(only)
        if method == "leaseAcquire":  # also renews, for the same token
            if self._lease_now() and self._lease["token"] != params["token"]:
                raise RuntimeError(
                    f"Station '{self.station.name}' is in use by {self._lease['holder']}")
            ttl = float(params.get("ttl", 30))
            self._lease = {"holder": params["holder"], "token": params["token"],
                           "expires": time.monotonic() + ttl}
            self._tell_lease(f"{params['holder']} on FLEX station {self.station.name}", ttl)
            return True
        if method == "leaseRelease":
            if self._lease and self._lease["token"] == params.get("token"):
                self._lease = None
                self._tell_lease(None)
                if params.get("safe"):
                    self._make_safe()
            return True
        return _UNKNOWN

    def _describe(self, methods: bool = False) -> dict:
        instruments = {}
        names = {id(inst): n for n, inst in self.station.instruments.items()}
        for name, inst in self.station.instruments.items():
            instruments[name] = {
                "class": f"{type(inst).__module__}.{type(inst).__qualname__}",
                "address": inst.address,
                "parameters": {p.name: p.describe() for p in inst.parameters.values()},
                **({"methods": inst.methods()} if methods else {}),
                # parts made by the composite itself (simulated) are not station instruments
                "uses": {slot: names.get(id(part)) for slot, part in inst.components.items()},
                "part_of": self.station.owner(name),
            }
        self._forget_clients(time.time())
        merged: dict[tuple[str, str], dict[str, Any]] = {}  # one row per PC and label
        for c in self._clients.values():
            row = merged.setdefault((c["address"], c["client"]), {**c, "requests": 0, "connections": 0})
            row["requests"] += c["requests"]
            row["connections"] += 1
            row["since"], row["last"] = min(row["since"], c["since"]), max(row["last"], c["last"])
        clients = sorted(merged.values(), key=lambda c: c["last"], reverse=True)
        return {"station": self.station.name, "pub_port": self.pub_port, "instruments": instruments,
                "failed": self.station.failed,
                "released": {name: dict(entry) for name, entry in self.station.released.items()},
                "lease": self._lease["holder"] if self._lease_now() else None,
                "clients": [dict(c) for c in clients]}

    # -- instrument workers --------------------------------------------------

    def _work(self, q: queue.Queue) -> None:
        """One worker: commands for its instruments, one at a time, in the order received."""
        while True:
            item = q.get()
            if item is None:
                return
            if item[0] is _POLL:
                _, name, param = item
                inst = self.station.instruments.get(name)
                if inst is None:  # released: nothing to read
                    continue
                try:
                    parameter = inst.parameters[param]
                    value = parameter.get()  # also emits parameter.update, for live views
                    # only these timed reads are stored: one row per interval, whatever
                    # scripts and clients read or set in between
                    self._monitor_log.record(parameter.full_name, value, time.time(), parameter.unit)
                except Exception as e:
                    self.log.warning("Monitor read %s.%s failed: %s", name, param, e)
                continue
            if item[0] is _SAFE:
                name = item[1]
                inst = self.station.instruments.get(name)
                if inst is None:  # released since this was queued
                    continue
                error = None
                try:
                    inst.make_safe()
                except Exception as e:
                    error = str(e)
                    self.log.error("%s", e)
                self._publish("instrument.safe", instrument=name, error=error, ts=time.time())
                continue
            identity, request = item
            req_id = request.get("id")
            params = request.get("params") or {}
            name = params["instrument"]
            if request.get("method") in _OWN:
                self._own(identity, req_id, request["method"], name)
                continue
            inst = self.station.instruments.get(name)
            if inst is None:  # released while this request waited in the queue
                self._replies.put((identity, self._error(req_id, -32004, f"{name} is released from FLEX")))
                self._wake()
                continue
            try:
                method = request["method"]
                if method == "get":
                    result = inst.parameters[params["parameter"]].get()
                elif method == "set":
                    inst.parameters[params["parameter"]].set(params["value"])
                    result = None
                else:
                    result = self._call(name, inst, params)
                self._replies.put((identity, self._reply(req_id, result)))
            except KeyError as e:
                self._replies.put((identity, self._error(req_id, -32602, f"{name}: no parameter {e}")))
            except Exception as e:
                self._replies.put((identity, self._error(req_id, -32000, f"{name}: {e}")))
            self._wake()

    def _own(self, identity: bytes, req_id: Any, method: str, name: str) -> None:
        """Release or acquire ``name`` on its worker, after the commands queued before."""
        try:
            if method == "release":
                names = self.station.release(name)
            else:
                names = self.station.acquire(name)
                for n in names:
                    self._worker_for(n)  # a composite and its parts share the worker again
                    self._callable[n] = set(self.station.instruments[n].methods())
            if names:
                self._publish(f"instrument.{method}d", instrument=name, names=names, ts=time.time())
            self._replies.put((identity, self._reply(req_id, names)))
        except Exception as e:
            self._replies.put((identity, self._error(req_id, -32000, str(e))))
        self._wake()

    def _call(self, name: str, inst: Any, params: dict) -> Any:
        operation = params["method"]
        args, kwargs = params.get("args", []), params.get("kwargs", {})
        if rules.is_read(inst, operation):
            return getattr(inst, operation)(*args, **kwargs)
        error = None
        try:
            return getattr(inst, operation)(*args, **kwargs)
        except Exception as e:
            error = str(e)
            raise
        finally:  # the record of what was done to the hardware, and by which call
            self._publish("instrument.call", instrument=name, method=operation, args=args,
                          kwargs=kwargs, error=error, ts=time.time())

    def _schedule(self, name: str, params: list[str], interval: float) -> None:
        q = self._workers[name][1]
        next_due = time.monotonic()
        while self._running:
            if time.monotonic() >= next_due:
                for p in params:
                    q.put((_POLL, name, p))
                next_due = time.monotonic() + interval
            time.sleep(min(0.05, interval / 4))

    # -- events ------------------------------------------------------------

    def _on_parameter(self, *, event: str, **payload) -> None:
        self._publish(event, **payload)

    def _publish(self, event: str, **payload) -> None:
        payload.update(seq=next(self._seq), event=event, station=self.station.name)
        self._events.put((event, json.dumps(payload, default=_jsonable).encode()))
        if self._running and threading.current_thread() is not self._thread:
            self._wake()

    # -- json-rpc ----------------------------------------------------------

    @staticmethod
    def _reply(req_id: Any, result: Any) -> bytes:
        return json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}, default=_jsonable).encode()

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> bytes:
        return json.dumps({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}).encode()
