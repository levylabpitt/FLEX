"""One FLEX process per PC: the station server, the runner and the dashboard.

``flex serve`` runs a :class:`Host` in a console. ``flex app`` runs the same
host with a tray icon and no console. Either way there is one process, and
closing it stops everything in it.

The station can be stopped and started again without leaving the process, so
that the dashboard stays reachable while it is down: that is how an edited
flex.toml is applied, and how a station that failed to load is retried.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from flex.config import FlexConfig, load_config
from flex.log import add_file_log, get_logger, remove_log_handler
from flex.runner import RunServer
from flex.server import StationServer
from flex.station import Station

DASHBOARD_PORT = 8756


class Host:
    def __init__(self, config: str | Path | None = None):
        """``config``: a flex.toml path; by default the active one, read again at every start."""
        self.config_path = config
        self._lock = threading.RLock()
        self._file_log: logging.Handler | None = None
        self.log = get_logger("host")
        self.config: FlexConfig | None = None
        self.station: Station | None = None
        self.server: StationServer | None = None
        self.runner: RunServer | None = None
        #: why the last start failed, until one succeeds
        self.error: str | None = None
        #: set by the desktop app: brings its window to the front (see ``flex.tray``)
        self.show_window: Callable[[], None] | None = None

    @property
    def running(self) -> bool:
        return self.server is not None

    def read_config(self) -> FlexConfig:
        """The configuration this host runs on: the running station's, or the file as it is now."""
        return self.config if self.running and self.config else load_config(self.config_path)

    def start(self) -> bool:
        """Load the station from flex.toml and serve it. A failure is kept in
        :attr:`error` and logged instead of raised: the process and its
        dashboard stay up so the configuration can be fixed."""
        with self._lock:
            if self.running:
                return True
            station = server = runner = None
            try:
                cfg = load_config(self.config_path)
                if self._file_log is None:  # the tray app has no console to show errors in
                    self._file_log = add_file_log(Path(cfg.data.root) / "serve.log", logging.INFO,
                                                  max_bytes=2_000_000)
                station = Station.load(cfg)
                server = StationServer(station, port=cfg.server.port)
                if cfg.runner.enabled:
                    runner = RunServer(
                        f"tcp://127.0.0.1:{server.port}", root=Path(cfg.data.root) / "runs",
                        port=cfg.runner.port, call_timeout=cfg.runner.call_timeout,
                        token=cfg.server.token, approval=cfg.runner.approval, config=cfg.source,
                    )
                server.start()
                if runner:
                    runner.start()
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"
                self.log.error("The station did not start: %s", self.error)
                for part in (runner, server, station):
                    if part is not None:
                        try:
                            part.stop() if part is not station else part.close()
                        except Exception:
                            pass
                return False
            self.config, self.station, self.server, self.runner = cfg, station, server, runner
            self.error = None
            return True

    def stop(self) -> None:
        """Stop the runner (aborting a run in progress, with its cleanup), then the station."""
        with self._lock:
            if self.runner is not None:
                self.runner.stop()  # first: an aborted script's cleanup still needs the station
            if self.server is not None:
                self.server.stop()
            if self.station is not None:
                self.station.close()
            self.station = self.server = self.runner = None
            if self._file_log is not None:  # reopened by the next start, under its data root
                remove_log_handler(self._file_log)
                self._file_log = None

    def restart(self) -> bool:
        with self._lock:
            self.stop()
            return self.start()

    def status(self) -> dict[str, Any]:
        """What this PC's station is doing; never raises."""
        station, runner = self.station, self.runner
        enabled = True
        try:
            enabled = (self.config or load_config(self.config_path)).runner.enabled
        except Exception:
            pass
        return {
            "station": station is not None,
            "runner": runner is not None,
            "runner_enabled": enabled,
            "instruments": list(station.instruments) if station else [],
            "failed": dict(station.failed) if station else {},
            "run": runner.active() if runner else None,
            "pending": runner.pending() if runner else 0,
            "error": self.error,
        }


def serve_dashboard(host: Host, port: int = DASHBOARD_PORT):
    """Serve the dashboard for ``host`` on a background thread; returns the
    server (set ``should_exit`` to stop it). Needs the ``[app]`` extra."""
    try:
        import uvicorn

        from flex.dashboard.app import create_app
    except ImportError as e:
        raise ImportError("The dashboard needs the [app] extra: pip install flex-core[app]") from e

    server = uvicorn.Server(uvicorn.Config(create_app(host), host="127.0.0.1", port=port,
                                           log_level="warning"))
    threading.Thread(target=server.run, daemon=True, name="flex-dashboard").start()
    return server
