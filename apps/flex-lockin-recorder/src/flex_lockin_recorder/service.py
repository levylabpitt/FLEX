"""The recorder in a process of its own, served to the window and to FLEX.

A recording goes on when the window closes or crashes: the window starts this process
(:meth:`Client.connect`) and only talks to it. ``flex-lockin-recorder --headless`` runs it alone.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from flex.appkit import AppRunning, AppServer
from flex.config import load_config
from flex.protocols.zmq import ZMQInstrument, ZMQInstrumentError
from flex.station import listening
from flex_lockin_recorder import PORT, TITLE

NAME = "recorder"
IDLE_EXIT = 30.0  # s without the window, when it started this


def data_dir() -> Path:
    """For the settings and the log, not for recordings."""
    return Path(load_config().data.root) / "lockin-recorder"


class Client:
    """The window's side, for one thread: ``client.call("start_sweep", config={...})``."""

    def __init__(self, port: int = PORT, client: str = "Lock-in Recorder window"):
        self.port, self.client = port, client
        self.events = ""  # where the server publishes, once connected
        self._link: ZMQInstrument | None = None

    def call(self, method: str, timeout: float = 60.0, **params: Any) -> Any:
        return self._request("call", timeout, instrument=NAME, method=method, kwargs=params)

    def _request(self, rpc: str, timeout: float, **params: Any) -> Any:
        from flex_lockin_recorder.instrument import RecorderError

        if self._link is None:
            self._link = ZMQInstrument("window", f"tcp://127.0.0.1:{self.port}", connect_check=False)
        try:
            return self._link.call(rpc, {**params, "client": self.client}, timeout=timeout)
        except ZMQInstrumentError as e:
            raise RecorderError(str(e).partition(" failed: ")[2].removeprefix(f"{NAME}: ")) from e
        except TimeoutError:
            raise TimeoutError("the recorder does not answer") from None

    def connect(self, sim: bool = False) -> None:
        """Start the recorder on this PC if it does not run."""
        from flex_lockin_recorder.instrument import RecorderError

        if not listening(self.port):
            self._start(sim)
        try:
            info = self._request("describe", 5.0)
        except (RecorderError, TimeoutError):
            info = {}
        if not isinstance(info, dict) or info.get("station") != TITLE:
            raise RecorderError(f"port {self.port} is used by another program (the lockin-recorder for FLEX v1?): "
                                "close that first")
        self.events = f"tcp://127.0.0.1:{info['pub_port']}"
        if self.call("get_state")["simulated"] != sim:
            raise RecorderError("the recorder already runs " + ("with the real lock-in" if sim else "on the simulation")
                                + ": close that first")

    def _start(self, sim: bool) -> None:
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        process = subprocess.Popen(
            [sys.executable, "-m", "flex_lockin_recorder", "--headless", "--exit-when-idle", "--port", str(self.port),
             *(["--sim"] if sim else [])],
            cwd=Path.home(), creationflags=flags, start_new_session=os.name != "nt",
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.monotonic() + 30
        while not listening(self.port):
            if process.poll() is not None or time.monotonic() > end:
                raise RuntimeError(f"the recorder did not start, see {data_dir() / 'service.log'}")
            time.sleep(0.1)

    def close(self) -> None:
        if self._link is not None:
            self._link.close()
            self._link = None


def serve(port: int | None = PORT, sim: bool = False) -> AppServer:
    """The recorder, served to the window and to FLEX."""
    from flex_lockin_recorder.instrument import LockinRecorder

    recorder = LockinRecorder(NAME, data_dir() / ("settings_sim.json" if sim else "settings.json"), simulate=sim)
    server = AppServer(TITLE, {NAME: recorder}, port)
    recorder.held_by = server.lease
    return server


def wait(server: AppServer, exit_when_idle: bool = False) -> None:
    """Until the window quits it or, if the window started it and is gone, nothing uses it."""
    recorder = server.station.instruments[NAME]
    used = time.monotonic()
    while not recorder.quitting:
        if recorder.busy or server.lease():
            used = time.monotonic()
        if exit_when_idle and time.monotonic() - max(used, recorder.polled_at) > IDLE_EXIT:
            break
        time.sleep(0.2)
    time.sleep(0.3)  # let the reply to quit out


def run(port: int, sim: bool, exit_when_idle: bool) -> None:
    data_dir().mkdir(parents=True, exist_ok=True)
    file = logging.handlers.RotatingFileHandler(data_dir() / "service.log", maxBytes=1_000_000, backupCount=3,
                                                encoding="utf-8")
    log = logging.getLogger("flex_lockin_recorder")
    log.setLevel(logging.INFO)
    for handler in (file, logging.StreamHandler()):
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
    try:
        server = serve(port, sim)
    except AppRunning as e:
        log.error("%s", e)
        sys.exit(str(e))
    except Exception:
        log.exception("The recorder did not start")
        raise
    log.info("Serving on %s", server.address)
    try:
        wait(server, exit_when_idle)
    except KeyboardInterrupt:
        pass
    finally:
        server.close()
