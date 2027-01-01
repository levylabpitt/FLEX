"""The dashboard's HTTP API, served by the FLEX process (see :mod:`flex.host`).

The page (``index.html`` and the scripts in ``static/``) connects to this PC's
station server or any other PC's, builds the Bench from its ``describe``, and
gets its event stream over a WebSocket.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import socket
import threading
import tomllib
from concurrent.futures import ThreadPoolExecutor
from importlib.resources import files
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from flex import __version__ as flex_version
from flex import components
from flex.client import connect
from flex.config import USER_CONFIG, FlexConfig, find_config
from flex.host import Host
from flex.log import get_logger
from flex.protocols.zmq import ZMQInstrumentError
from flex.runner import RunClient
from flex.shortcuts import icon_path

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
_LOCAL_NAMES = {"127.0.0.1", "localhost", "::1"}  # as urlsplit reports them
_HOST = re.compile(r"^[\w.\-]+$")
_STATIC = {"js": "text/javascript", "css": "text/css"}
_STATIC_NAME = re.compile(r"^[\w\-]+\.(js|css)$")


class ConfigText(BaseModel):
    text: str


class StationOp(BaseModel):
    address: str


class Reason(BaseModel):
    reason: str = ""


class InstrumentOp(BaseModel):
    address: str
    instrument: str


class ParamOp(BaseModel):
    address: str
    instrument: str
    parameter: str


class ParamSet(ParamOp):
    value: Any


class _StationHub:
    """Lazy connections to station servers, fanning their events out to
    websocket clients. One ZMQ link per server, guarded by a lock (REQ is
    lockstep and dashboard requests run on a thread pool)."""

    def __init__(self, config):
        self.config = config  # () -> FlexConfig
        self.loop: asyncio.AbstractEventLoop | None = None
        self.log = get_logger("dashboard.stations")
        self._connections: dict[str, tuple[Any, threading.Lock]] = {}
        self._clients: set[asyncio.Queue] = set()
        self._lock = threading.Lock()

    def connection(self, address: str):
        with self._lock:
            entry = self._connections.get(address)
            if entry is None:
                # this PC's token goes to this PC's station only, never to another host
                parts = urlsplit(address)
                cfg = self.config()
                local = parts.hostname in _LOCAL_NAMES and parts.port == cfg.server.port
                conn = connect(address, timeout=3.0, token=cfg.server.token if local else "",
                               client=f"dashboard on {socket.gethostname()}")
                conn.subscribe(lambda e, a=address: self._fan_out(e, a), events=("",))
                entry = self._connections[address] = (conn, threading.Lock())
            return entry

    def drop(self, address: str) -> None:
        """Forget a dead connection so the next request reconnects."""
        with self._lock:
            entry = self._connections.pop(address, None)
        if entry is not None:
            with contextlib.suppress(Exception):
                entry[0].close()

    def _fan_out(self, event: dict, address: str) -> None:
        event["address"] = address
        if self.loop is None:
            return
        for q in list(self._clients):
            self.loop.call_soon_threadsafe(self._offer, q, event)

    @staticmethod
    def _offer(q: asyncio.Queue, event: dict) -> None:
        with contextlib.suppress(asyncio.QueueFull):
            q.put_nowait(event)

    def register(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self._clients.add(q)
        return q

    def unregister(self, q: asyncio.Queue) -> None:
        self._clients.discard(q)

    def close(self) -> None:
        for address in list(self._connections):
            self.drop(address)


def create_app(host: Host | None = None) -> FastAPI:
    """``host``: the process's station host, which the header's Start / Restart /
    Stop and a saved configuration act on. Without one the station shows as stopped."""
    host = host or Host()

    def config() -> FlexConfig:
        """The configuration of the host this dashboard belongs to (`flex serve --config`)."""
        return host.read_config()

    def config_file():
        return find_config(host.config_path)

    hub = _StationHub(config)

    @contextlib.asynccontextmanager
    async def _lifespan(app: FastAPI):
        hub.loop = asyncio.get_running_loop()
        yield
        hub.close()

    app = FastAPI(title="FLEX Dashboard", version=flex_version, lifespan=_lifespan)

    @app.middleware("http")
    async def _localhost_only(request: Request, call_next):
        # Reject foreign Host headers (CSRF / DNS rebinding on a localhost tool).
        host = (request.headers.get("host") or "").lower()
        if ":" in host and not host.endswith("]"):
            host = host.rpartition(":")[0]
        if host not in _LOCAL_HOSTS:
            return JSONResponse({"detail": "Forbidden host"}, status_code=403)
        # a JSON content type forces a CORS preflight, so other sites cannot trigger writes
        if request.method in ("POST", "PUT") and "application/json" not in request.headers.get("content-type", ""):
            return JSONResponse({"detail": "JSON required"}, status_code=403)
        return await call_next(request)

    # -- stations ------------------------------------------------------------

    @app.get("/api/stations")
    def station(host: str = "", port: int = 0, keep: bool = False):
        """Describe a station server: the one at ``host:port``, or this PC's own.
        ``keep`` reuses the open connection, for the page's periodic refresh."""
        local_port = config().server.port
        host, port = host or "localhost", port or local_port
        view = {"host": host, "port": port, "local": host in _LOCAL_HOSTS and port == local_port}
        address = f"tcp://{host}:{port}"
        try:
            if not _HOST.match(host) or not 0 < port < 65536:
                raise ValueError("Not a valid address")
            if not keep:
                hub.drop(address)  # reconnect: the station may have restarted with other instruments
            conn, lock = hub.connection(address)
            with lock:
                info = conn.describe(methods=True)
        except Exception as e:
            hub.drop(address)
            return {**view, "address": address, "ok": False, "error": str(e)}
        return {**view, "address": address, "ok": True, "station": info["station"],
                "instruments": info["instruments"], "failed": info.get("failed", {}),
                "released": info.get("released", {}),
                "lease": info.get("lease"), "clients": info.get("clients", [])}

    @app.post("/api/stations/get")
    def station_get(op: ParamOp):
        try:
            conn, lock = hub.connection(op.address)
            with lock:
                value = conn.instruments[op.instrument].parameters[op.parameter].get()
        except KeyError as e:
            raise HTTPException(404, f"No such instrument/parameter: {e}") from e
        except Exception as e:
            raise HTTPException(502, str(e)) from e
        return {"value": value}

    @app.post("/api/stations/set")
    def station_set(op: ParamSet):
        try:
            conn, lock = hub.connection(op.address)
            with lock:
                conn.instruments[op.instrument].parameters[op.parameter].set(op.value)
        except KeyError as e:
            raise HTTPException(404, f"No such instrument/parameter: {e}") from e
        except Exception as e:
            raise HTTPException(502, str(e)) from e
        return {"ok": True}

    @app.post("/api/stations/safe")
    def station_safe(op: StationOp):
        """Put every instrument of a station in its safe state. Never refused by the station."""
        try:
            conn, lock = hub.connection(op.address)
            with lock:
                conn.safe()
        except Exception as e:
            raise HTTPException(502, str(e)) from e
        return {"ok": True, "instruments": list(conn.instruments)}

    def _hand_over(op: InstrumentOp, method: str):
        try:
            conn, lock = hub.connection(op.address)
            with lock:
                names = getattr(conn, method)(op.instrument)
        except ZMQInstrumentError as e:
            raise HTTPException(409, str(e)) from None
        except Exception as e:
            raise HTTPException(502, str(e)) from e
        return {"ok": True, "names": names}

    @app.post("/api/stations/release")
    def station_release(op: InstrumentOp):
        """Close an instrument in the station so another program on that PC can open the
        hardware. Refused by the station while a run holds it."""
        return _hand_over(op, "release")

    @app.post("/api/stations/acquire")
    def station_acquire(op: InstrumentOp):
        """Connect a released instrument again, once its program has closed the hardware."""
        return _hand_over(op, "acquire")

    @app.websocket("/ws/events")
    async def ws_events(ws: WebSocket):
        await ws.accept()
        q = hub.register()
        try:
            while True:
                await ws.send_json(await q.get())
        except WebSocketDisconnect:
            pass
        finally:
            hub.unregister(q)

    # -- apps ---------------------------------------------------------------

    @app.get("/api/apps")
    def installed_apps(check: bool = True):
        """The apps installed beside this FLEX: whether each runs (``running``, None with
        ``check`` off) and which of this station's flex.toml entries reach it (``entries``,
        flex.remote at its port)."""
        from flex.config import load_config
        from flex.station import listening

        found = components.apps()
        try:
            cfg = load_config(host.config_path)
        except Exception:
            cfg = FlexConfig()
        out = []
        for name, info in sorted(found.items(), key=lambda kv: kv[1]["title"].lower()):
            port = info.get("port")
            entries = [n for n, spec in cfg.instruments.items()
                       if port and spec.driver == "flex.remote" and urlsplit(spec.address).port == port]
            out.append({"name": name, **info, "running": None, "entries": entries})
        if check and out:
            # A closed port takes the whole timeout on Windows, so ask them all at once.
            with ThreadPoolExecutor(len(out)) as pool:
                states = pool.map(lambda a: bool(a["port"]) and listening(a["port"]), out)
                for a, running in zip(out, states, strict=True):
                    a["running"] = running
        return out

    @app.get("/api/apps/{name}/icon")
    def app_icon(name: str):
        info = components.apps().get(name)
        if info is None:
            raise HTTPException(404, f"No app '{name}'")
        return Response(icon_path(info).read_bytes(), media_type="image/x-icon")

    @app.post("/api/apps/{name}/open")
    def open_app(name: str):
        """Start an installed app on this PC, with this FLEX's configuration."""
        try:
            components.launch_app(name, host.config_path)
        except components.ComponentError as e:
            raise HTTPException(404, str(e)) from None
        return {"ok": True}

    # -- drivers ------------------------------------------------------------

    @app.get("/api/drivers")
    def drivers():
        refs = components.available("drivers")
        return [{"name": name, "ref": refs[name]} for name in sorted(refs)]

    @app.post("/api/drivers/{name}/probe")
    def probe_driver(name: str):
        try:
            cls = components.resolve_driver(name)
            with cls(name) as device:
                return {"ok": True, "idn": device.idn()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # -- config --------------------------------------------------------------

    @app.get("/api/config/raw")
    def config_raw():
        source = config_file()
        text = source.read_text(encoding="utf-8") if source else ""
        return {"path": str(source or USER_CONFIG), "text": text}

    @app.put("/api/config/raw")
    def save_config(body: ConfigText):
        """Save flex.toml and restart an idle station so the edit takes effect. It is stopped
        before the write, while its old ports and data root still apply."""
        try:
            FlexConfig.model_validate(tomllib.loads(body.text))
        except Exception as e:
            raise HTTPException(422, f"Invalid configuration: {e}") from e
        state = host.status()
        restart = state["station"] and not state["run"]
        if restart:
            host.stop()
        target = config_file() or USER_CONFIG
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body.text, encoding="utf-8")
        if restart:
            host.start()
        return {"ok": True, "path": str(target), "restarted": restart, "run": state["run"]}

    # -- experiments -----------------------------------------------------

    @app.get("/api/experiments")
    def experiments(user: str = "", limit: int = 50):
        store = config().build_db()
        try:
            return [vars(e) for e in store.list_experiments(user=user or None, limit=limit)]
        finally:
            store.close()

    @app.get("/api/experiments/{experiment_id}")
    def experiment_detail(experiment_id: str):
        store = config().build_db()
        try:
            exp = store.get_experiment(experiment_id)
            if exp is None:
                raise HTTPException(404, f"No experiment {experiment_id}")
            return {
                "experiment": vars(exp),
                "measurements": [
                    {**vars(m), "file": vars(m.file) if m.file else None}
                    for m in store.list_measurements(experiment_id)
                ],
                "notes": [vars(n) for n in store.list_notes(experiment_id)],
                "cells": [vars(c) for c in store.list_cells(experiment_id)],
                "logs": [vars(entry) for entry in store.list_logs(experiment_id)],
                "instruments": [vars(i) for i in store.list_instruments(experiment_id)],
            }
        finally:
            store.close()

    # -- this PC's station ------------------------------------------------------

    @app.get("/api/app")
    def app_status():
        return host.status()

    @app.post("/api/app/show")
    def app_show():
        """Bring the desktop app's window to the front. ``shown`` is false when this
        FLEX has no window (it was started with ``flex serve``)."""
        show = getattr(host, "show_window", None)
        if show is None:
            return {"shown": False}
        show()
        return {"shown": True}

    @app.post("/api/app/{action}")
    def app_control(action: str):
        if action not in ("start", "stop", "restart"):
            raise HTTPException(404, f"No action '{action}'")
        getattr(host, action)()
        return {"ok": True}

    # -- runs (this PC's runner) ------------------------------------------------

    def _runner(call):
        cfg = config()
        try:
            with RunClient(f"tcp://127.0.0.1:{cfg.runner.port}", timeout=2.0,
                           token=cfg.server.token) as client:
                return call(client)
        except ZMQInstrumentError as e:
            raise HTTPException(409, str(e)) from None
        except Exception as e:
            raise HTTPException(503, f"Runner not reachable: {e}") from None

    @app.get("/api/runs")
    def runs():
        return _runner(lambda c: c.runs(30))

    @app.get("/api/runs/{run_id}")
    def run(run_id: str, since: int = 0):
        return _runner(lambda c: c.run(run_id, since))

    @app.post("/api/runs/abort")
    def abort_run():
        return _runner(lambda c: c.abort())

    @app.post("/api/runs/{run_id}/approve")
    def approve_run(run_id: str):
        """Start a run that is waiting for approval. This is the person's decision: nothing
        but this page and `flex approve` asks for it."""
        return _runner(lambda c: c.approve(run_id))

    @app.post("/api/runs/{run_id}/reject")
    def reject_run(run_id: str, body: Reason):
        return _runner(lambda c: c.reject(run_id, body.reason))

    # -- frontend -----------------------------------------------------------

    @app.get("/icon.png")
    def icon():
        return Response(files("flex.dashboard").joinpath("icon.png").read_bytes(), media_type="image/png")

    @app.get("/{name}.svg")
    def logo(name: str):
        if name not in ("logo", "logo-dark"):
            raise HTTPException(404, "Not found")
        return Response(files("flex.dashboard").joinpath(f"{name}.svg").read_bytes(),
                        media_type="image/svg+xml")

    @app.get("/static/{name}")
    def static(name: str):
        """The page's scripts and styles. Revalidated on every load, so an update shows at once."""
        kind = _STATIC.get(name.rpartition(".")[2])
        source = files("flex.dashboard").joinpath("static", name)
        if not kind or not _STATIC_NAME.match(name) or not source.is_file():
            raise HTTPException(404, "Not found")
        return Response(source.read_bytes(), media_type=kind, headers={"Cache-Control": "no-cache"})

    @app.get("/", response_class=HTMLResponse)
    def index():
        page = files("flex.dashboard").joinpath("index.html").read_text(encoding="utf-8")
        return page.replace("__VERSION__", flex_version)

    return app
