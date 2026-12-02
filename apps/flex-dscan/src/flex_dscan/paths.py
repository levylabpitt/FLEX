"""Where the d-scan app keeps what it saves: ``<FLEX data root>/dscan/<date>/``."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path


def root() -> Path:
    from flex.config import load_config

    return Path(load_config().data.root) / "dscan"


def session_dir() -> Path:
    """Today's folder for saved measurements and the session log."""
    folder = root() / datetime.now().strftime("%Y%m%d")
    folder.mkdir(parents=True, exist_ok=True)
    return folder
