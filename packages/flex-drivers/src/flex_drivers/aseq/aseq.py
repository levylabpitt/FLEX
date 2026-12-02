"""ASEQ Instruments CCD spectrometer (LR1 / HR1 / LR2 family), via the vendor's ``libspectr``.

Originally ported from <https://github.com/PVSensors/ASQESpectrometer> (MIT). The device
is a USB HID device, so there is no vendor driver to install: only the bundled library
(on Windows it needs the Microsoft Visual C++ 2008 runtime, normally present).

It is a local C library reached through ``ctypes``, so the driver subclasses
:class:`~flex.instrument.Instrument` directly. Used on its own::

    with ASEQSpectrometer(exposure_ms=20) as spec:
        wl, counts = spec.get_spectrum()

or from a station: ``[instruments.spectrometer] driver = "aseq.spectrometer"``.

Spectra come back as ``(wavelength_nm, values)``:

* :meth:`get_raw_frame` -- the whole raw frame (uint16, 3694 words), unprocessed.
* :meth:`get_spectrum` -- dark-level subtracted counts on the wavelength axis.
* :meth:`get_normalized_spectrum` -- additionally flat-field (pixel response) corrected.
* :meth:`get_calibrated_spectrum` -- additionally power calibrated (factory irradiance).
"""

from __future__ import annotations

import ctypes
import os
import platform
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

from flex.instrument import Instrument, Numbers, read

_LIB_DIR = Path(__file__).parent / "lib"

# Raw frame layout (from the vendor code): 3694 uint16 words. Optically black pixels at
# [15:31] and [3686:3692] give the dark level; the active pixels are [32:3685].
_FRAME_WORDS = 3694
_ACTIVE = slice(32, 3685)
_DARK_LEFT = slice(15, 31)
_DARK_RIGHT = slice(3686, 3692)
_NUM_PIXELS = _ACTIVE.stop - _ACTIVE.start  # 3653, the calibration table length

_EXPOSURE_UNIT_S = 10e-6  # the device counts exposure in units of 10 us
MAX_SCANS = 137  # on-device averages


def _lib_filename(plat: str = sys.platform, arch: str = "") -> str:
    """The ``libspectr`` file for this platform (see :data:`_LIB_DIR`)."""
    if plat == "win32":
        arch = arch or platform.architecture()[0]
        return "libspectr64bit.dll" if arch == "64bit" else "libspectr.dll"
    if plat == "darwin":
        return "libspectr.dylib"
    return "libspectr.so"


def _load_lib(library: str | Path | None = None) -> Any:
    """Load the vendor library and declare its C prototypes."""
    path = Path(library) if library else _LIB_DIR / _lib_filename()
    try:
        lib = ctypes.CDLL(str(path))
    except OSError as e:
        raise OSError(f"Could not load {path.name}: {e}. On Windows this library needs the "
                      "Microsoft Visual C++ 2008 SP1 Redistributable (x64).") from e

    u8, u16, u32, i32 = ctypes.c_uint8, ctypes.c_uint16, ctypes.c_uint32, ctypes.c_int
    P = ctypes.POINTER
    protos = {
        "getDeviceCount": ([], u32),
        "connectToDeviceByIndex": ([u32], i32),
        "disconnectDevice": ([], None),
        "setAcquisitionParameters": ([u16, u16, u8, u32], i32),
        "getAcquisitionParameters": ([P(u16), P(u16), P(u8), P(u32)], i32),
        "setFrameFormat": ([u16, u16, u8, P(u16)], i32),
        "getStatus": ([P(u8), P(u16)], i32),
        "getFrame": ([P(u16), u16], i32),
        "clearMemory": ([], i32),
        "triggerAcquisition": ([], i32),
        "readFlash": ([P(u8), u32, u32], i32),
    }
    for name, (argtypes, restype) in protos.items():
        fn = getattr(lib, name)
        fn.argtypes = argtypes
        fn.restype = restype
    return lib


def list_devices(library: str | Path | None = None) -> int:
    """How many ASEQ spectrometers are visible on USB."""
    return int(_load_lib(library).getDeviceCount())


class ASEQSpectrometer(Instrument):
    """ASEQ CCD spectrometer, connected over USB; no address needed.

    Parameters: ``exposure`` (ms), ``num_scans`` (on-device averages) and
    ``spectrum`` (dark-subtracted counts; log or record it, the wavelength axis
    is :meth:`get_wavelength`).
    """

    def __init__(
        self,
        name: str = "spectrometer",
        *,
        exposure_ms: float = 10.0,
        num_scans: int = 1,
        index: int = 0,
        calibration_file: str | Path | None = None,
        capture_timeout: float = 10.0,
        library: str | Path | None = None,
        **kwargs: Any,
    ):
        """
        Args:
            name: Instrument name used in logs, snapshots and experiments.
            exposure_ms: Initial integration time, in milliseconds.
            num_scans: Initial number of on-device averages (1 to 137).
            index: Which device to open when several are connected.
            calibration_file: A ``.clbr`` / ``calib.txt`` file. If not given, the
                calibration is read from the device's own flash memory on first use.
            capture_timeout: Seconds, on top of the expected exposure, to wait for a
                frame before raising ``TimeoutError`` (the vendor code waits forever).
            library: Path of the vendor library, if not the bundled one.
        """
        super().__init__(name, **kwargs)
        self._capture_timeout = capture_timeout
        self._calibration_file = calibration_file
        self._calibration_loaded = False
        self._wavelength: np.ndarray | None = None
        self._norm_coef: np.ndarray | None = None
        self._power_coef: np.ndarray | None = None
        self._bck_at = 1.0
        self._flip = False  # True if the device's pixel order runs from red to blue
        self._connected = False
        self._stale = False
        self._params = {
            "num_of_scans": self._scans(num_scans),
            "num_of_blank_scans": 0,
            "exposure_time": self._ticks(exposure_ms),
            "scan_mode": 3,  # averaging, wait for the software trigger
            "num_of_start_element": 0,
            "num_of_end_element": 3647,
            "reduction_mode": 0,  # no pixel binning: the frame layout above depends on it
        }

        self.lib = _load_lib(library)
        count = int(self.lib.getDeviceCount())
        if count == 0:
            raise ConnectionError(f"{name}: no ASEQ spectrometer found on USB")
        if not 0 <= index < count:
            raise ConnectionError(f"{name}: device index {index} requested, {count} device(s) found")
        self._check(self.lib.connectToDeviceByIndex(index), "connectToDeviceByIndex")
        self._connected = True
        try:
            self._configure_acquisition()
            self.serial = self._read_serial()
        except Exception:
            self.close()
            raise
        self._address = f"usb://aseq/{self.serial or index}"

        self.exposure = self.add_parameter(
            "exposure", getter=lambda: self.exposure_ms,
            setter=lambda v: setattr(self, "exposure_ms", v),
            unit="ms", vals=Numbers(0.01, 60_000), doc="Integration time.")
        self.add_parameter(  # not an attribute: `num_scans` is the property below
            "num_scans", getter=lambda: self.num_scans,
            setter=lambda v: setattr(self, "num_scans", v),
            vals=Numbers(1, MAX_SCANS), doc="Spectra averaged on the device per measurement.")
        self.spectrum = self.add_parameter(
            "spectrum", getter=lambda: self.get_spectrum()[1], unit="counts",
            doc="Dark-subtracted spectrum; the wavelength axis is get_wavelength().")

    # -- lifecycle -----------------------------------------------------------

    def close(self) -> None:
        """Disconnect. Safe to call more than once."""
        if self._connected:
            self._connected = False
            self.lib.disconnectDevice()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def idn(self) -> dict[str, str | None]:
        return {"vendor": "ASEQ Instruments", "model": "CCD spectrometer", "serial": self.serial,
                "firmware": None}

    def _check(self, code: int, what: str) -> None:
        if code != 0:
            raise RuntimeError(f"{self.name}: libspectr {what} failed (code {code})")

    # -- configuration -------------------------------------------------------

    @staticmethod
    def _ticks(exposure_ms: float) -> int:
        ticks = round(float(exposure_ms) * 1e-3 / _EXPOSURE_UNIT_S)
        if ticks < 1:
            raise ValueError("exposure must be at least 0.01 ms")
        return ticks

    @staticmethod
    def _scans(value: int) -> int:
        if not 1 <= int(value) <= MAX_SCANS:
            raise ValueError(f"num_scans must be in 1..{MAX_SCANS}")
        return int(value)

    def _configure_acquisition(self) -> None:
        p = self._params
        self._check(self.lib.setAcquisitionParameters(
            p["num_of_scans"], p["num_of_blank_scans"], p["scan_mode"], p["exposure_time"]),
            "setAcquisitionParameters")
        num_pixels = ctypes.c_uint16(0)
        self._check(self.lib.setFrameFormat(
            p["num_of_start_element"], p["num_of_end_element"], p["reduction_mode"],
            ctypes.byref(num_pixels)), "setFrameFormat")
        # The first frame after a change is still taken with the old settings (seen on LR2
        # units); get_raw_frame discards it.
        self._stale = True

    @property
    def exposure_ms(self) -> float:
        """Integration time in milliseconds."""
        return self._params["exposure_time"] * _EXPOSURE_UNIT_S * 1e3

    @exposure_ms.setter
    def exposure_ms(self, value: float) -> None:
        self._params["exposure_time"] = self._ticks(value)
        self._configure_acquisition()

    @property
    def num_scans(self) -> int:
        """Spectra averaged on the device per measurement (1 to 137)."""
        return self._params["num_of_scans"]

    @num_scans.setter
    def num_scans(self, value: int) -> None:
        self._params["num_of_scans"] = self._scans(value)
        self._configure_acquisition()

    def get_acquisition_parameters(self) -> dict[str, int]:
        """The parameters as the device reports them back."""
        scans, blanks = ctypes.c_uint16(), ctypes.c_uint16()
        mode, exposure = ctypes.c_uint8(), ctypes.c_uint32()
        self._check(self.lib.getAcquisitionParameters(
            ctypes.byref(scans), ctypes.byref(blanks), ctypes.byref(mode), ctypes.byref(exposure)),
            "getAcquisitionParameters")
        return {"num_of_scans": scans.value, "num_of_blank_scans": blanks.value,
                "scan_mode": mode.value, "exposure_time_10us": exposure.value}

    # -- acquisition ---------------------------------------------------------

    def get_raw_frame(self) -> np.ndarray:
        """Trigger and read one raw frame: uint16, 3694 words, unprocessed."""
        if self._stale:
            self._stale = False
            self._acquire()  # the frame taken with the previous settings
        return self._acquire()

    def _acquire(self) -> np.ndarray:
        self._check(self.lib.clearMemory(), "clearMemory")
        self._check(self.lib.triggerAcquisition(), "triggerAcquisition")
        status, frames = ctypes.c_uint8(0), ctypes.c_uint16(0)
        expected = self.exposure_ms * 1e-3 * self.num_scans
        deadline = time.monotonic() + expected + self._capture_timeout
        while True:
            self._check(self.lib.getStatus(ctypes.byref(status), ctypes.byref(frames)), "getStatus")
            if frames.value > 0:
                break
            if time.monotonic() > deadline:
                raise TimeoutError(f"{self.name}: no frame within {expected + self._capture_timeout:.1f} s")
            time.sleep(min(0.005, max(expected / 10, 0.001)))
        buffer = (ctypes.c_uint16 * _FRAME_WORDS)()
        self._check(self.lib.getFrame(buffer, 0xFFFF), "getFrame")  # 0xFFFF: the averaged frame
        return np.ctypeslib.as_array(buffer).copy()

    def _dark_subtracted(self) -> np.ndarray:
        data = self.get_raw_frame().astype(np.float64)
        dark = (data[_DARK_LEFT].mean() + data[_DARK_RIGHT].mean()) / 2
        active = data[_ACTIVE] - dark
        return active[::-1] if self._flip else active

    @property
    def wavelength(self) -> np.ndarray:
        """The wavelength axis in nm, ascending."""
        self._ensure_calibration()
        return self._wavelength

    @read
    def get_wavelength(self) -> np.ndarray:
        """The wavelength axis in nm, ascending (the axis of every spectrum)."""
        return self.wavelength

    def get_spectrum(self) -> tuple[np.ndarray, np.ndarray]:
        """``(wavelength_nm, counts)``: dark-level subtracted, no flat-field or power calibration."""
        self._ensure_calibration()
        return self._wavelength, self._dark_subtracted()

    def get_normalized_spectrum(self) -> tuple[np.ndarray, np.ndarray]:
        """``(wavelength_nm, intensity)``: dark subtracted and flat-field normalized."""
        wl, data = self.get_spectrum()
        return wl, data / self._norm_coef

    def get_calibrated_spectrum(self) -> tuple[np.ndarray, np.ndarray]:
        """``(wavelength_nm, intensity)``: additionally power calibrated."""
        wl, data = self.get_normalized_spectrum()
        return wl, data * self._power_coef / (self._params["exposure_time"] * self._bck_at)

    def get_raw_spectrum(self) -> np.ndarray:
        """The raw frame (FLEX 2.0.0a1 name of :meth:`get_raw_frame`)."""
        return self.get_raw_frame()

    @read
    def capture_frame(self) -> np.ndarray:
        """The raw frame (FLEX 2.0.0a1 name of :meth:`get_raw_frame`)."""
        return self.get_raw_frame()

    # -- calibration ---------------------------------------------------------

    def read_flash(self, offset: int = 0, size: int = 1000) -> bytes:
        """Raw bytes of the device's flash memory, where the factory calibration lives."""
        buffer = (ctypes.c_uint8 * size)()
        self._check(self.lib.readFlash(buffer, offset, size), "readFlash")
        return bytes(buffer)

    def read_calibration(self) -> str:
        """The factory calibration stored on the device, as text (serial number first)."""
        offset, chunk, cap = 0, 1000, 100_000
        data = bytearray()
        while offset <= cap:
            chunk_bytes = self.read_flash(offset, chunk)
            stop = chunk_bytes.find(b"\xff\xff")
            if stop != -1:
                data.extend(chunk_bytes[:stop])
                break
            data.extend(chunk_bytes)
            offset += chunk
        return bytes(data).decode("utf-8", errors="ignore")

    def _read_serial(self) -> str | None:
        """The serial number: the first line of the calibration in flash."""
        try:
            first = self.read_flash(0, 64).split(b"\n", 1)[0]
        except RuntimeError as e:
            self.log.warning("Could not read the serial number: %s", e)
            return None
        text = first.replace(b"\xff", b"").decode("utf-8", errors="ignore").strip()
        return text or None

    def _ensure_calibration(self) -> None:
        """Load the wavelength axis and the normalization and power coefficients.

        Source order: ``calibration_file=``, else ``calib.txt`` in the working
        directory, else the device's flash memory.
        """
        if self._calibration_loaded:
            return
        path = next((c for c in (self._calibration_file, "calib.txt") if c and os.path.exists(c)), None)
        if path:
            with open(path, encoding="utf-8") as f:
                lines = [ln.strip() for ln in f if ln.strip()]
            source = str(path)
        else:
            lines = [ln.strip() for ln in self.read_calibration().splitlines() if ln.strip()]
            source = "device flash"
        try:
            self._bck_at = float(lines[1])
            start = next(i for i, ln in enumerate(lines) if _is_wavelength(ln))
            wl = np.array(lines[start:start + _NUM_PIXELS], dtype=np.float64)
            norm = np.array(lines[start + _NUM_PIXELS:start + 2 * _NUM_PIXELS], dtype=np.float64)
            power = np.array(lines[start + 2 * _NUM_PIXELS:start + 3 * _NUM_PIXELS], dtype=np.float64)
            if not len(wl) == len(norm) == len(power) == _NUM_PIXELS:
                raise ValueError(f"short calibration table ({len(wl)}/{len(norm)}/{len(power)})")
            norm[norm == 0] = 1.0
            # LR2 units store the table from red to blue: flip, so spectra come out ascending
            self._flip = bool(wl[0] > wl[-1])
            if self._flip:
                wl, norm, power = wl[::-1].copy(), norm[::-1].copy(), power[::-1].copy()
            self._wavelength, self._norm_coef, self._power_coef = wl, norm, power
            self.log.info("Calibration loaded from %s (%.1f to %.1f nm)", source, wl[0], wl[-1])
        except (IndexError, StopIteration, ValueError) as e:
            self.log.warning("No calibration from %s (%s); using a placeholder axis", source, e)
            self._bck_at = 1.0
            self._wavelength = np.linspace(385.0, 1089.0, _NUM_PIXELS)
            self._norm_coef = np.ones(_NUM_PIXELS)
            self._power_coef = np.ones(_NUM_PIXELS)
        self._calibration_loaded = True


def _is_wavelength(line: str) -> bool:
    try:
        return float(line) > 200.0  # nm: locates the wavelength table in the calibration
    except ValueError:
        return False
