"""Where scans made through FLEX are saved: ``<FLEX data root>/piezoscanner/<date>/``.

The desktop app keeps its own data folder (File → Data folder…); both write the
same HDF5 layout, and either opens the other's files.
"""

from __future__ import annotations

from pathlib import Path


def root() -> Path:
    from flex.config import load_config

    return Path(load_config().data.root) / "piezoscanner"
