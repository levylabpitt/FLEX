"""One owner of the DAQ cards per PC.

DAQmx reserves the cards only while a run plays, so two programs could take turns on
the outputs without either noticing. The app holds this lock for as long as it has the
cards. The operating system releases it when the process ends, even in a crash.
"""

from __future__ import annotations

import os

from .config import config_path


class HardwareBusy(RuntimeError):
    """Another PiezoScanner holds the DAQ cards."""


class HardwareLock:
    def __init__(self, folder: str | None = None):
        folder = folder or os.path.dirname(config_path())
        os.makedirs(folder, exist_ok=True)
        self.path = os.path.join(folder, "hardware.lock")
        self._fh = None

    def acquire(self) -> None:
        fh = open(self.path, "a+b")
        try:
            _lock(fh)
        except OSError:
            fh.close()
            raise HardwareBusy("PiezoScanner is already running on this PC, with the DAQ cards open.") from None
        self._fh = fh

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is not None:
            _unlock(fh)
            fh.close()


if os.name == "nt":
    import msvcrt

    def _lock(fh) -> None:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(fh) -> None:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(fh) -> None:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fh) -> None:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
