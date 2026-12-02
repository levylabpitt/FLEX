"""Where the pulse shaper keeps its calibrations and measurements.

Both live under FLEX's data folder (``[data] root`` in flex.toml), so the app,
a FLEX station and run scripts on the same PC share them::

    <data root>/pulse-shaper/calibration/     the active calibrations, loaded at start-up
    <data root>/pulse-shaper/calibration/history/   every calibration ever accepted
    <data root>/pulse-shaper/data/<date>/     measurements, saved shapes and session logs

The first time the calibration folder is used it is seeded with the calibration
this package ships (``defaults/``): the lab unit's measured stripe map and phase
calibration. Simulated calibrations never go into it.
"""

from __future__ import annotations

import shutil
from datetime import datetime
from functools import cache
from importlib.resources import files
from pathlib import Path

#: Files of the active calibration, in the calibration folder.
PIXELMAP = "pixelmap.json"


def phase_file(mode: str = "LO") -> str:
    return f"phase_{mode.upper()}.npz"


@cache
def root() -> Path:
    from flex.config import load_config

    return Path(load_config().data.root) / "pulse-shaper"


@cache
def calibration_dir() -> Path:
    """The active calibrations. Seeded from the package defaults on first use."""
    folder = root() / "calibration"
    folder.mkdir(parents=True, exist_ok=True)
    for name in (PIXELMAP, phase_file("LO")):
        if not (folder / name).exists():
            shutil.copy(str(files("flex_pulse_shaper").joinpath("defaults", name)), folder / name)
    return folder


def history_dir(sim: bool = False) -> Path:
    """Every calibration accepted so far. The simulator keeps its own."""
    return (root() / "sim" / "calibration" if sim else calibration_dir() / "history")


def data_dir() -> Path:
    return root() / "data"


def session_dir() -> Path:
    """Today's folder for measurements and logs."""
    folder = data_dir() / datetime.now().strftime("%Y%m%d")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def defaults_dir() -> Path:
    """The calibration shipped with the package: what the simulator uses, read-only."""
    return Path(str(files("flex_pulse_shaper").joinpath("defaults")))


def default_pixelmap() -> Path:
    return defaults_dir() / PIXELMAP
