"""Hardware-facing core. GUI-free; importable and testable without Qt or a DAQ."""

from __future__ import annotations

from .config import AppConfig, load_config, load_position, save_config, save_position
from .engine import Engine
from .lock import HardwareBusy, HardwareLock
from .plans import PLANES, ScanSpec, SweepSpec
from .rig import Rig


def open_rig(config: AppConfig, *, fallback: bool = True) -> tuple[Rig, str | None]:
    """The DAQ cards if possible, otherwise the simulator: ``(rig, reason)``, where
    ``reason`` explains a fallback. :class:`HardwareBusy` is raised when another
    PiezoScanner has the cards; ``fallback=False`` raises any other failure too."""
    from .simrig import SimRig

    if config.daq.simulate:
        return SimRig(config), None
    lock = HardwareLock()
    lock.acquire()
    try:
        from .rig import DaqRig

        rig = DaqRig(config)
    except Exception as exc:  # noqa: BLE001
        lock.release()
        if not fallback:
            raise
        return SimRig(config), str(exc)
    rig.lock = lock  # released by Engine.shutdown, after the rig is closed
    return rig, None


__all__ = ["AppConfig", "Engine", "HardwareBusy", "HardwareLock", "PLANES", "Rig", "ScanSpec",
           "SweepSpec", "load_config", "load_position", "open_rig", "save_config", "save_position"]
