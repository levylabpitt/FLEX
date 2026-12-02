"""Jenoptik SLM-S640d spatial light modulator (USB): two liquid-crystal masks of 640 stripes.

Jenoptik's ``slms.dll`` is 32-bit only, so the driver runs it in a helper process
(``_slms_server.py``) under a 32-bit Python and forwards each call to it, one JSON
object per line. To the user it is an ordinary instrument::

    with JenoptikSLM() as slm:                   # finds, connects and initialises
        print(slm.version(), slm.temperature("A"))
        slm.direct("A", 4095)                    # every stripe of mask A to the top level
        slm.set_levels(levels_a, levels_b)       # 640 levels per mask, 0..4095

or from a station::

    [instruments.slm]
    driver = "jenoptik.slm_s640d"
    guid = "19980008664C20B1"                    # this unit; empty means the only one attached

Drive levels: 0 is no voltage (largest retardance), 4095 is the top voltage (mask nearly
inactive). :meth:`init` sets every stripe to 0 and both masks to the LOW voltage range
(0 to 4.5 V); :meth:`set_high_voltage` selects the 0 to 8 V range. Setup: a 32-bit
Python (``uv python install cpython-3.12-windows-x86``) and the libusb-win32 driver for
the device (Jenoptik's installer, or Zadig).
"""

from __future__ import annotations

import collections
import json
import queue
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

import numpy as np

from flex.instrument import Instrument, limits, read

N_PIXELS = 640  # stripes per mask
MAX_LEVEL = 4095  # 12-bit drive level
DISPLAYS = ("A", "B")

_SERVER = Path(__file__).with_name("_slms_server.py")
PYTHON32_SPEC = "cpython-3.12-windows-x86"


class SLMError(RuntimeError):
    """The SLM, its library or the helper process reported an error."""


def find_python32() -> str:
    """Path of a 32-bit Python, located through uv."""
    uv = shutil.which("uv")
    if uv is None:
        raise SLMError("uv not found on PATH: it is needed to locate a 32-bit Python "
                       "(or pass python32= the path of one)")
    found = subprocess.run([uv, "python", "find", PYTHON32_SPEC], capture_output=True, text=True)
    if found.returncode != 0 or not found.stdout.strip():
        raise SLMError(f"No 32-bit Python found. Install one with:  uv python install {PYTHON32_SPEC}\n"
                       f"{found.stderr}".strip())
    return found.stdout.strip()


def _levels(values: Any) -> list[int]:
    """640 drive levels, checked before anything is sent."""
    v = np.asarray(values, dtype=np.float64)
    if v.shape != (N_PIXELS,):
        raise ValueError(f"need {N_PIXELS} levels, got shape {v.shape}")
    if not np.all(np.isfinite(v)):
        raise ValueError("levels must be finite numbers")
    if v.min() < 0 or v.max() > MAX_LEVEL:
        raise ValueError(f"levels must be in 0..{MAX_LEVEL}, got {v.min():g}..{v.max():g}")
    return np.rint(v).astype(int).tolist()


class JenoptikSLM(Instrument):
    """Jenoptik SLM-S640d.

    Parameters: ``temperature_a`` and ``temperature_b`` (°C, the liquid crystal's
    temperature at sensors A and B). The safe state is :meth:`init`: every stripe at
    level 0 and both masks in the LOW voltage range.
    """

    def __init__(self, name: str = "slm", *, guid: str = "", initialize: bool = True,
                 python32: str = "", timeout: float = 15.0, **kwargs: Any):
        """
        Args:
            name: Instrument name used in logs, snapshots and experiments.
            guid: The device's 16-hex-digit GUID. Empty: the only SLM attached (an
                error if there are several).
            initialize: Run :meth:`init` after connecting. False attaches to a running
                SLM without disturbing its pattern.
            python32: Path of a 32-bit Python for the helper process; by default one is
                located through uv.
            timeout: Seconds to wait for each reply from the helper.
        """
        super().__init__(name, **kwargs)
        self._timeout = timeout
        self._lock = threading.Lock()
        self._replies: queue.Queue[str] = queue.Queue()
        self._stderr: collections.deque[str] = collections.deque(maxlen=50)
        self._proc: subprocess.Popen | None = None
        self.guid = ""
        self._proc = subprocess.Popen(
            [python32 or find_python32(), "-I", str(_SERVER)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            threading.Thread(target=self._pump, args=(self._proc.stdout, self._replies.put),
                             daemon=True, name=f"{name}-replies").start()
            threading.Thread(target=self._pump, args=(self._proc.stderr, self._stderr.append),
                             daemon=True, name=f"{name}-stderr").start()
            self._reply("startup")  # raises if the vendor library could not be loaded
            devices = self.find_devices()
            if not devices:
                raise SLMError("No SLM found on USB (is it powered, with the libusb-win32 driver installed?)")
            wanted = guid.upper().removeprefix("0X") if guid else ""
            if not wanted:
                if len(devices) > 1:
                    raise SLMError(f"Several SLMs attached ({', '.join(devices)}): give guid= one of them")
                wanted = devices[0]
            if wanted not in devices:
                raise SLMError(f"No SLM with GUID {wanted} (attached: {', '.join(devices)})")
            self.guid = self._call("connect", wanted)
            self._address = f"usb://jenoptik/{self.guid}"
            self.log.info("Connected to SLM %s", self.guid)
            if initialize:
                self.init()
        except BaseException:
            self._stop_helper()  # a failed connection leaves no process behind
            raise

        self.temperature_a = self.add_parameter(
            "temperature_a", getter=lambda: self.temperature("A"), unit="°C",
            doc="Liquid-crystal temperature at sensor A")
        self.temperature_b = self.add_parameter(
            "temperature_b", getter=lambda: self.temperature("B"), unit="°C",
            doc="Liquid-crystal temperature at sensor B")

    # -- the helper process ----------------------------------------------------

    @staticmethod
    def _pump(stream, sink) -> None:
        for line in iter(stream.readline, ""):
            sink(line)

    def _reply(self, what: str) -> Any:
        try:
            line = self._replies.get(timeout=self._timeout)
        except queue.Empty:
            # a late reply would be taken for the answer to the next request: stop instead
            self._stop_helper()
            raise SLMError(f"No reply from the SLM helper to {what!r} within {self._timeout:g} s; "
                           f"it was stopped. {self._helper_stderr()}".strip()) from None
        reply = json.loads(line)
        if not reply["ok"]:
            raise SLMError(f"{what}: {reply['error']}")
        return reply.get("result")

    def _call(self, op: str, *args: Any) -> Any:
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                raise SLMError(f"The SLM helper has exited. {self._helper_stderr()}".strip())
            try:
                proc.stdin.write(json.dumps({"op": op, "args": list(args)}) + "\n")
                proc.stdin.flush()
            except OSError as e:
                raise SLMError(f"The SLM helper has exited ({e}). {self._helper_stderr()}".strip()) from None
            return self._reply(op)

    def _helper_stderr(self) -> str:
        return "".join(self._stderr).strip()[-2000:]

    def _stop_helper(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)

    def close(self) -> None:
        """Disconnect, leaving the current pattern on the SLM, and stop the helper.
        Safe to call more than once."""
        proc = self._proc
        if proc is None:
            return
        if proc.poll() is None:
            try:
                self._call("quit")
                proc.wait(timeout=5)
            except Exception:
                pass
        self._stop_helper()

    def __del__(self):
        try:
            self._stop_helper()
        except Exception:
            pass

    def idn(self) -> dict[str, str | None]:
        try:
            v = self.version()
            firmware = f"{v.get('major')}.{v.get('minor')} ({v.get('date')})"
        except Exception:
            firmware = None
        return {"vendor": "Jenoptik", "model": "SLM-S640d", "serial": self.guid or None,
                "firmware": firmware}

    # -- the device --------------------------------------------------------------

    @read
    def find_devices(self) -> list[str]:
        """GUIDs of the SLMs attached over USB."""
        return self._call("find")

    def init(self) -> None:
        """Reset: clear stored patterns, every stripe to level 0, LOW voltage range on both masks."""
        self._call("init")

    def safe(self) -> None:
        """The SLM's off state: :meth:`init`."""
        self.init()

    def exit_modulator(self) -> None:
        """Clear stored patterns and sequences (levels unchanged). :meth:`init` resumes."""
        self._call("exit_modulator")

    @read
    def version(self) -> dict:
        """Firmware version and date."""
        return self._call("version")

    @read
    def config(self) -> dict:
        """Displays, stripes, stored patterns and top voltage, as the device reports them."""
        return self._call("config")

    @read
    @limits(sensor=DISPLAYS)
    def temperature(self, sensor: str = "A") -> float:
        """Liquid-crystal temperature in °C at sensor A or B."""
        return self._call("temperature", sensor)

    def text(self, command: str) -> str:
        """A raw text command (manual section 6.4), e.g. ``"?ver"``. Not checked against
        any limit: prefer the methods above."""
        return self._call("text", command)

    @limits(display=DISPLAYS)
    def set_high_voltage(self, display: str, high: bool = True) -> None:
        """Select the HIGH (0 to 8 V) or LOW (0 to 4.5 V) voltage range of a mask."""
        self._call("set_high_voltage", display, bool(high))

    @read
    @limits(display=DISPLAYS)
    def is_high_voltage(self, display: str) -> bool:
        """Whether a mask is in the HIGH voltage range."""
        return self._call("is_high_voltage", display)

    @read
    def adc(self) -> int:
        """The built-in ADC (0..4095 for 0..1 V), e.g. for a photodiode feedback signal."""
        return self._call("adc")

    # -- drive levels ------------------------------------------------------------

    @limits(display=DISPLAYS, value=(0, MAX_LEVEL))
    def direct(self, display: str, value: int) -> None:
        """Every stripe of a mask to one level."""
        self._call("direct", display, int(value))

    @limits(display=DISPLAYS, stripe=(0, N_PIXELS - 1), value=(0, MAX_LEVEL))
    def direct_stripe(self, display: str, stripe: int, value: int) -> None:
        """One stripe to a level. ``stripe`` counts from 0 (the device counts from 1)."""
        self._call("direct_stripe", display, int(stripe) + 1, int(value))

    @limits(display=DISPLAYS)
    def direct_pattern(self, display: str, values: Any) -> None:
        """640 levels to a mask, at once."""
        self._call("direct_pattern", display, _levels(values))

    def set_levels(self, levels_a: Any, levels_b: Any) -> None:
        """Both masks, 640 levels each. Both are checked before either is written."""
        a, b = _levels(levels_a), _levels(levels_b)
        self._call("direct_pattern", "A", a)
        self._call("direct_pattern", "B", b)

    @limits(display=DISPLAYS)
    def write_pattern(self, display: str, pattern: int, values: Any) -> None:
        """Store 640 levels as pattern ``pattern`` of a mask (lost at power-off); see
        :meth:`activate_pattern`."""
        self._call("write_pattern", display, int(pattern), _levels(values))

    def activate_pattern(self, pattern: int) -> None:
        """Show stored pattern ``pattern`` on both masks."""
        self._call("activate_pattern", int(pattern))

    @limits(display=DISPLAYS)
    def get_pattern(self, display: str, pattern: int) -> np.ndarray:
        """The levels of stored pattern ``pattern`` of a mask."""
        return np.array(self._call("get_pattern", display, int(pattern)), dtype=np.uint16)
