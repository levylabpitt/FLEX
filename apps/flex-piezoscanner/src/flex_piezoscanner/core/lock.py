"""One owner of the piezo hardware per PC, across processes.

The PiezoScanner window and a FLEX station can both open the DSA cards. Each
DAQmx run reserves them only while it plays, so two programs could take turns
on the outputs between runs without either noticing. Whoever opens the real
hardware therefore holds this lock first, for as long as it has the cards.
The lock is the operating system's (a byte-range lock on Windows, ``flock``
elsewhere), so it is released when the holder exits, even if it crashes.
"""

from __future__ import annotations

import json
import os
import socket
import time

from .config import config_path


class HardwareBusy(RuntimeError):
    """Another program holds the piezo hardware."""


def lock_folder() -> str:
    return os.path.dirname(config_path())


class HardwareLock:
    def __init__(self, owner: str, folder: str | None = None):
        folder = folder or lock_folder()
        os.makedirs(folder, exist_ok=True)
        self.owner = owner
        self.path = os.path.join(folder, "hardware.lock")
        self.info_path = os.path.join(folder, "hardware.owner")
        self._fh = None

    @property
    def held(self) -> bool:
        return self._fh is not None

    def acquire(self) -> None:
        """Take the lock, or raise :class:`HardwareBusy` naming who holds it."""
        if self._fh is not None:
            return
        fh = open(self.path, "a+b")
        try:
            _lock(fh)
        except OSError:
            fh.close()
            raise HardwareBusy(f"The piezo hardware is in use by {self.holder() or 'another program'}. "
                               "Close that program, or release the piezo from FLEX, first.") from None
        self._fh = fh
        try:
            with open(self.info_path, "w", encoding="utf-8") as out:
                json.dump({"owner": self.owner, "pid": os.getpid(), "host": socket.gethostname(),
                           "since": time.time()}, out)
        except OSError:
            pass

    def holder(self) -> str:
        """Who holds the lock, as its holder described itself (best effort)."""
        try:
            with open(self.info_path, encoding="utf-8") as fh:
                info = json.load(fh)
            return f"{info.get('owner', 'a program')} (process {info.get('pid', '?')})"
        except (OSError, ValueError):
            return ""

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            _unlock(fh)
        except OSError:
            pass
        fh.close()

    def __enter__(self) -> "HardwareLock":
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()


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
