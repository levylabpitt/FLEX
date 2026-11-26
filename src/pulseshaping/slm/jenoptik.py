"""Jenoptik SLM-S640d driver (USB).

Jenoptik's ``slms.dll`` is 32-bit only, so this class starts ``_slms_server.py`` in a
32-bit Python (installed with ``uv python install cpython-3.12-windows-x86``) and
forwards calls to it. From the user's side it is an ordinary object::

    from pulseshaping.slm import JenoptikSLM

    with JenoptikSLM() as slm:           # finds, connects and initialises
        print(slm.version(), slm.temperature("A"))
        slm.direct("A", 4095)            # all stripes of mask A to max drive
        slm.set_levels(levels_a, levels_b)   # 640 values each, 0..4095

Drive levels: 0 = no voltage = maximum retardance; 4095 = max voltage = mask nearly
inactive. ``init`` sets every stripe to 0 and both masks to LOW voltage mode
(0-4.5 V); ``set_high_voltage`` switches to the 0-8 V range. The factory
calibration on the CD exists for both modes (``*_LO_`` / ``*_HI_``).
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import numpy as np

from .dualmask import MAX_LEVEL, N_PIXELS

log = logging.getLogger(__name__)

_SERVER = Path(__file__).with_name("_slms_server.py")
PYTHON32_SPEC = "cpython-3.12-windows-x86"
DEFAULT_GUID = "19980008664C20B1"  # this lab's unit (from the factory calibration file names)


def find_python32() -> str:
    """Path of a 32-bit Python, located through uv."""
    uv = shutil.which("uv")
    if uv is None:
        raise RuntimeError("uv not found on PATH (needed to locate the 32-bit Python)")
    r = subprocess.run([uv, "python", "find", PYTHON32_SPEC], capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError(
            f"32-bit Python not found. Install it with:  uv python install {PYTHON32_SPEC}\n{r.stderr}"
        )
    return r.stdout.strip()


class SLMError(RuntimeError):
    pass


class JenoptikSLM:
    def __init__(self, guid: str | None = None, *, initialize: bool = True, timeout: float = 15.0):
        """
        Args:
            guid: 16-hex-digit device GUID. ``None`` connects to the only device found
                (or to :data:`DEFAULT_GUID` if several are attached).
            initialize: Run ``init`` after connecting (all stripes -> 0, LOW voltage).
                Set False to attach to a running SLM without disturbing its pattern.
            timeout: Seconds to wait for each reply from the helper process.
        """
        self._timeout = timeout
        self._lock = threading.Lock()
        self._proc = subprocess.Popen(
            [find_python32(), "-I", str(_SERVER)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._read_reply("startup")  # raises if the DLL couldn't load

        devices = self.find_devices()
        if not devices:
            self.close()
            raise SLMError("No SLM found on USB (is it powered, and is the libusb-win32 driver installed?)")
        if guid is None:
            guid = devices[0] if len(devices) == 1 else DEFAULT_GUID
        guid = guid.upper().removeprefix("0X")
        if guid not in devices:
            self.close()
            raise SLMError(f"GUID {guid} not among connected devices {devices}")
        self.guid = self._call("connect", guid)
        log.info("Connected to SLM %s", self.guid)
        if initialize:
            self.init()

    # -- plumbing --------------------------------------------------------------

    def _read_reply(self, what: str):
        result: list = []
        t = threading.Thread(target=lambda: result.append(self._proc.stdout.readline()), daemon=True)
        t.start()
        t.join(self._timeout)
        if not result or not result[0]:
            err = ""
            if self._proc.poll() is not None:
                err = self._proc.stderr.read()
            raise SLMError(f"No reply from SLM helper for {what!r}. {err}".strip())
        reply = json.loads(result[0])
        if not reply["ok"]:
            raise SLMError(reply["error"])
        return reply.get("result")

    def _call(self, op: str, *args):
        with self._lock:
            if self._proc.poll() is not None:
                raise SLMError("SLM helper process has exited")
            self._proc.stdin.write(json.dumps({"op": op, "args": list(args)}) + "\n")
            self._proc.stdin.flush()
            return self._read_reply(op)

    def close(self) -> None:
        """Disconnect (leaves the current pattern on the SLM) and stop the helper."""
        proc = getattr(self, "_proc", None)
        if proc is None or proc.poll() is not None:
            return
        try:
            self._call("quit")
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    def __enter__(self) -> JenoptikSLM:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    # -- device ----------------------------------------------------------------

    def find_devices(self) -> list[str]:
        return self._call("find")

    def init(self) -> None:
        """Reset: clear patterns/sequences, all stripes -> 0, LOW voltage mode."""
        self._call("init")

    def exit_modulator(self) -> None:
        """Clear patterns/sequences (drive levels unchanged). Needs ``init`` to resume."""
        self._call("exit_modulator")

    def version(self) -> dict:
        return self._call("version")

    def config(self) -> dict:
        return self._call("config")

    def temperature(self, sensor: str = "A") -> float:
        """LC temperature in deg C (sensors A/B on the left/right of display A)."""
        return self._call("temperature", sensor)

    def text(self, command: str) -> str:
        """Raw text command, e.g. ``"?ver"``, ``"?temp a"`` (manual section 6.4)."""
        return self._call("text", command)

    def set_high_voltage(self, display: str, high: bool = True) -> None:
        self._call("set_high_voltage", display, high)

    def is_high_voltage(self, display: str) -> bool:
        return self._call("is_high_voltage", display)

    def adc(self) -> int:
        """Built-in ADC (0..4095 = 0..1 V), e.g. for a photodiode feedback signal."""
        return self._call("adc")

    # -- drive levels ----------------------------------------------------------

    @staticmethod
    def _check_levels(values) -> list[int]:
        v = np.asarray(values)
        if v.shape != (N_PIXELS,):
            raise ValueError(f"need {N_PIXELS} values, got shape {v.shape}")
        if v.min() < 0 or v.max() > MAX_LEVEL:
            raise ValueError(f"levels must be in 0..{MAX_LEVEL}")
        return np.rint(v).astype(int).tolist()

    def direct(self, display: str, value: int) -> None:
        """All stripes of ``display`` ('A'/'B') to one level."""
        if not 0 <= value <= MAX_LEVEL:
            raise ValueError(f"level must be in 0..{MAX_LEVEL}")
        self._call("direct", display, int(value))

    def direct_stripe(self, display: str, stripe: int, value: int) -> None:
        """One stripe. ``stripe`` is 0-based here (0..639); the device counts from 1."""
        self._call("direct_stripe", display, int(stripe) + 1, int(value))

    def direct_pattern(self, display: str, values) -> None:
        """Write 640 levels to ``display`` immediately."""
        self._call("direct_pattern", display, self._check_levels(values))

    def set_levels(self, levels_a, levels_b) -> None:
        """Write both masks (640 levels each)."""
        self.direct_pattern("A", levels_a)
        self.direct_pattern("B", levels_b)

    # stored patterns (up to 64, lost at power-off), activated for A and B together
    def write_pattern(self, display: str, pattern: int, values) -> None:
        self._call("write_pattern", display, int(pattern), self._check_levels(values))

    def activate_pattern(self, pattern: int) -> None:
        self._call("activate_pattern", int(pattern))

    def get_pattern(self, display: str, pattern: int) -> np.ndarray:
        return np.array(self._call("get_pattern", display, int(pattern)), dtype=np.uint16)


if __name__ == "__main__":  # quick manual check:  uv run python -m pulseshaping.slm.jenoptik
    logging.basicConfig(level=logging.INFO)
    with JenoptikSLM(initialize=False) as s:
        print(s.version(), s.config(), s.temperature("A"), s.temperature("B"), file=sys.stdout)
