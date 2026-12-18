"""Hardware-facing core. GUI-free; importable and testable without Qt or a DAQ."""

from __future__ import annotations

from .config import AppConfig, load_config, load_position, save_config, save_position
from .engine import Engine
from .lock import HardwareBusy, HardwareLock
from .plans import PLANES, ScanSpec, SweepSpec
from .rig import Rig


def open_rig(config: AppConfig, *, owner: str = "the PiezoScanner window", fallback: bool = True,
             realtime: bool = True) -> tuple[Rig, str | None]:
    """Real hardware if possible, otherwise the simulator.

    Returns ``(rig, reason)``; ``reason`` explains a fallback to simulation.
    Real hardware is opened only by the holder of the :class:`HardwareLock`
    (``owner`` says who that is); :class:`HardwareBusy` is raised, never hidden
    behind the simulator, when another program has it. ``fallback=False``
    raises any other failure too, instead of simulating.
    """
    from .simrig import SimRig

    if config.daq.simulate:
        return SimRig(config, realtime=realtime), None
    lock = HardwareLock(owner)
    lock.acquire()
    try:
        from .rig import DaqRig

        rig = DaqRig(config)
    except Exception as exc:  # noqa: BLE001 - any failure → simulator, loudly
        lock.release()
        if not fallback:
            raise
        return SimRig(config, realtime=realtime), str(exc)
    rig.lock = lock  # released by Engine.shutdown, after the rig is closed
    return rig, None


__all__ = ["AppConfig", "Engine", "HardwareBusy", "HardwareLock", "PLANES", "Rig", "ScanSpec",
           "SweepSpec", "load_config", "load_position", "open_rig", "save_config", "save_position"]
