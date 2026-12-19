"""PiezoScanner serves its instrument to FLEX from its own process.

The app owns the DSA cards, like the LevyLab LabVIEW apps own theirs: the window
works on the :class:`~flex_piezoscanner.core.Engine` directly (full-rate scope,
live image), and the same engine is served as a FLEX instrument on :data:`PORT`.
FLEX's station lists it as::

    [instruments.piezo]
    driver = "flex.remote"
    address = "tcp://localhost:29520"

While a FLEX run holds the station it holds this server too: the window shows
what the run does and keeps its controls locked until the run ends.
"""

from __future__ import annotations

from typing import Any

from flex.appkit import AppRunning, AppServer

#: commands on this port, events on the next one
PORT = 29520
NAME = "piezo"


def serve(engine: Any, config: Any, *, port: int | None = PORT, data_dir: str = "",
          token: str = "") -> tuple[Any, AppServer]:
    """(instrument, server) for a running engine; the engine stays the caller's.
    Raises :class:`~flex.appkit.AppRunning` when the port is taken."""
    from .instrument import PiezoScanner

    inst = PiezoScanner(NAME, app_config=config, engine=engine, data_dir=data_dir)
    try:
        server = AppServer("PiezoScanner", {NAME: inst}, port, token=token)
    except AppRunning:
        inst.close()
        raise
    server.announce()
    return inst, server


__all__ = ["PORT", "NAME", "serve", "AppRunning"]
