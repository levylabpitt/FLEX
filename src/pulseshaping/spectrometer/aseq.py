"""ASEQ Instruments CCD spectrometer (LR1 / HR1 family), via the vendor's ``libspectr`` library.

Originally ported from <https://github.com/PVSensors/ASQESpectrometer> (MIT); now
standalone (numpy + ctypes only). The device is a USB HID device, so no vendor
driver install is needed -- only the bundled DLL (which needs the MSVC 2008
runtime, normally present on Windows).

Usage::

    from pulseshaping.spectrometer import ASEQSpectrometer

    with ASEQSpectrometer() as spec:
        spec.exposure_ms = 20
        wl, counts = spec.get_spectrum()
"""

from __future__ import annotations

import ctypes
import logging
import os
import platform
import sys
import time
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

_LIB_DIR = Path(__file__).parent / "lib"

# Raw frame layout (from vendor code): 3694 uint16 words. Optically-black pixels at
# [15:31] and [3686:3692] give the dark level; active pixels are [32:3685].
_FRAME_WORDS = 3694
_ACTIVE = slice(32, 3685)
_DARK_LEFT = slice(15, 31)
_DARK_RIGHT = slice(3686, 3692)
_NUM_PIXELS = _ACTIVE.stop - _ACTIVE.start  # 3653, = calibration table length

_EXPOSURE_UNIT_S = 10e-6  # device exposure unit is 10 us


def _lib_filename(plat: str = sys.platform) -> str:
    if plat == "win32":
        return "libspectr64bit.dll" if platform.architecture()[0] == "64bit" else "libspectr.dll"
    if plat == "darwin":
        return "libspectr.dylib"
    return "libspectr.so"


_lib: ctypes.CDLL | None = None


def _load_lib() -> ctypes.CDLL:
    """Load the vendor library once and declare the C prototypes."""
    global _lib
    if _lib is not None:
        return _lib
    path = _LIB_DIR / _lib_filename()
    try:
        lib = ctypes.CDLL(str(path))
    except OSError as e:
        raise OSError(
            f"Could not load {path.name}: {e}. On Windows this DLL needs the "
            "Microsoft Visual C++ 2008 SP1 Redistributable (x64)."
        ) from e

    u8, u16, u32, i32 = ctypes.c_uint8, ctypes.c_uint16, ctypes.c_uint32, ctypes.c_int
    P = ctypes.POINTER
    protos = {
        "getDeviceCount": ([], u32),
        "connectToDevice": ([ctypes.c_char_p], i32),
        "connectToDeviceByIndex": ([u32], i32),
        "disconnectDevice": ([], None),
        "setAcquisitionParameters": ([u16, u16, u8, u32], i32),
        "getAcquisitionParameters": ([P(u16), P(u16), P(u8), P(u32)], i32),
        "setFrameFormat": ([u16, u16, u8, P(u16)], i32),
        "setExposure": ([u32, u8], i32),
        "getStatus": ([P(u8), P(u16)], i32),
        "getFrame": ([P(u16), u16], i32),
        "clearMemory": ([], i32),
        "triggerAcquisition": ([], i32),
        "resetDevice": ([], i32),
        "readFlash": ([P(u8), u32, u32], i32),
    }
    for name, (argtypes, restype) in protos.items():
        fn = getattr(lib, name)
        fn.argtypes = argtypes
        fn.restype = restype
    _lib = lib
    return lib


def list_devices() -> int:
    """Number of ASEQ spectrometers visible on USB."""
    return int(_load_lib().getDeviceCount())


class ASEQSpectrometer:
    """ASEQ CCD spectrometer.

    Spectra come back as ``(wavelength_nm, intensity)``:

    * :meth:`get_raw_frame`       -- the full raw uint16 frame, no processing.
    * :meth:`get_spectrum`        -- dark-level subtracted counts on the wavelength axis
                                     (what you usually want for pulse shaping).
    * :meth:`get_normalized_spectrum` -- additionally flat-field (pixel response) corrected.
    * :meth:`get_calibrated_spectrum` -- additionally power-calibrated (factory irradiance cal).
    """

    def __init__(
        self,
        index: int = 0,
        *,
        exposure_ms: float = 10.0,
        num_scans: int = 1,
        calibration_file: str | Path | None = None,
        capture_timeout: float = 10.0,
    ):
        """
        Args:
            index: Which device to open if several are connected.
            exposure_ms: Initial integration time in milliseconds.
            num_scans: Initial number of on-device averages.
            calibration_file: Optional ``.clbr`` / ``calib.txt`` file. If not given,
                calibration is read from the device's flash on first use.
            capture_timeout: Extra seconds (on top of the expected exposure time)
                to wait for a frame before raising ``TimeoutError``.
        """
        self.lib = _load_lib()
        self._capture_timeout = capture_timeout
        self._calibration_file = calibration_file
        self._calibration_loaded = False
        self._wavelength: np.ndarray | None = None
        self._norm_coef: np.ndarray | None = None
        self._power_coef: np.ndarray | None = None
        self._bck_at = 1.0
        self._flip = False  # True if the device's pixel order is descending in wavelength

        self._params = {
            "num_of_scans": int(num_scans),
            "num_of_blank_scans": 0,
            "exposure_time": max(1, round(exposure_ms * 1e-3 / _EXPOSURE_UNIT_S)),
            "scan_mode": 3,  # averaging, wait for software trigger
            "num_of_start_element": 0,
            "num_of_end_element": 3647,
            "reduction_mode": 0,
        }

        n = list_devices()
        if n == 0:
            raise ConnectionError("No ASEQ spectrometer found on USB (getDeviceCount() == 0).")
        if index >= n:
            raise ConnectionError(f"Device index {index} requested but only {n} device(s) found.")
        self._check(self.lib.connectToDeviceByIndex(index), "connectToDeviceByIndex")
        self._connected = True
        self._configure_acquisition()
        log.info("Connected to ASEQ spectrometer #%d", index)

    # -- lifecycle -----------------------------------------------------------

    def close(self) -> None:
        if getattr(self, "_connected", False):
            self.lib.disconnectDevice()
            self._connected = False

    def __enter__(self) -> ASEQSpectrometer:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    @staticmethod
    def _check(code: int, what: str) -> None:
        if code != 0:
            raise RuntimeError(f"libspectr {what} failed (code {code})")

    # -- configuration -------------------------------------------------------

    def _configure_acquisition(self) -> None:
        p = self._params
        self._check(
            self.lib.setAcquisitionParameters(
                p["num_of_scans"], p["num_of_blank_scans"], p["scan_mode"], p["exposure_time"]
            ),
            "setAcquisitionParameters",
        )
        num_pixels = ctypes.c_uint16(0)
        self._check(
            self.lib.setFrameFormat(
                p["num_of_start_element"], p["num_of_end_element"], p["reduction_mode"],
                ctypes.byref(num_pixels),
            ),
            "setFrameFormat",
        )
        log.debug("Frame format set; device reports %d pixels", num_pixels.value)
        # The first frame after a parameter change is still taken with the old settings
        # (observed on LR2 units); get_raw_frame discards it.
        self._stale = True

    @property
    def exposure_ms(self) -> float:
        return self._params["exposure_time"] * _EXPOSURE_UNIT_S * 1e3

    @exposure_ms.setter
    def exposure_ms(self, value: float) -> None:
        ticks = round(value * 1e-3 / _EXPOSURE_UNIT_S)
        if ticks < 1:
            raise ValueError("exposure must be >= 0.01 ms")
        self._params["exposure_time"] = ticks
        self._configure_acquisition()

    @property
    def num_scans(self) -> int:
        return self._params["num_of_scans"]

    @num_scans.setter
    def num_scans(self, value: int) -> None:
        if not 1 <= value <= 137:
            raise ValueError("num_scans must be in 1..137")
        self._params["num_of_scans"] = int(value)
        self._configure_acquisition()

    def get_acquisition_parameters(self) -> dict[str, int]:
        """Read the parameters back from the device (to verify what it actually has)."""
        scans, blanks = ctypes.c_uint16(), ctypes.c_uint16()
        mode, exposure = ctypes.c_uint8(), ctypes.c_uint32()
        self._check(
            self.lib.getAcquisitionParameters(
                ctypes.byref(scans), ctypes.byref(blanks), ctypes.byref(mode), ctypes.byref(exposure)
            ),
            "getAcquisitionParameters",
        )
        return {
            "num_of_scans": scans.value, "num_of_blank_scans": blanks.value,
            "scan_mode": mode.value, "exposure_time_10us": exposure.value,
        }

    # -- acquisition ---------------------------------------------------------

    def get_raw_frame(self) -> np.ndarray:
        """Trigger and read one raw frame (uint16, length 3694, unprocessed)."""
        if self._stale:
            self._stale = False
            self._acquire()  # flush the frame taken with the previous settings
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
                raise TimeoutError(f"No frame within {expected + self._capture_timeout:.1f} s")
            time.sleep(min(0.005, max(expected / 10, 0.001)))
        buffer = (ctypes.c_uint16 * _FRAME_WORDS)()
        # 0xFFFF = "the averaged / latest frame" in the vendor API.
        self._check(self.lib.getFrame(buffer, 0xFFFF), "getFrame")
        return np.ctypeslib.as_array(buffer).copy()

    def _dark_subtracted(self) -> np.ndarray:
        data = self.get_raw_frame().astype(np.float64)
        dark = (data[_DARK_LEFT].mean() + data[_DARK_RIGHT].mean()) / 2
        active = data[_ACTIVE] - dark
        return active[::-1] if self._flip else active

    @property
    def wavelength(self) -> np.ndarray:
        self._ensure_calibration()
        return self._wavelength

    def get_spectrum(self) -> tuple[np.ndarray, np.ndarray]:
        """``(wavelength_nm, counts)``: dark-level subtracted, no flat-field / power cal."""
        self._ensure_calibration()
        return self._wavelength, self._dark_subtracted()

    def get_normalized_spectrum(self) -> tuple[np.ndarray, np.ndarray]:
        """``(wavelength_nm, intensity)``: dark subtracted and flat-field normalized."""
        wl, data = self.get_spectrum()
        return wl, data / self._norm_coef

    def get_calibrated_spectrum(self) -> tuple[np.ndarray, np.ndarray]:
        """``(wavelength_nm, intensity)``: additionally power-calibrated."""
        wl, data = self.get_normalized_spectrum()
        return wl, data * self._power_coef / (self._params["exposure_time"] * self._bck_at)

    # -- calibration ---------------------------------------------------------

    def read_flash(self, offset: int = 0, size: int = 1000) -> bytes:
        buffer = (ctypes.c_uint8 * size)()
        self._check(self.lib.readFlash(buffer, offset, size), "readFlash")
        return bytes(buffer)

    def _read_calibration_from_flash(self) -> bytes:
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
        return bytes(data)

    def _ensure_calibration(self) -> None:
        """Load wavelength axis + normalization/power coefficients.

        Source order: ``calibration_file=``, else ``calib.txt`` in the CWD, else device flash.
        """
        if self._calibration_loaded:
            return
        path = next((c for c in (self._calibration_file, "calib.txt") if c and os.path.exists(c)), None)
        if path:
            with open(path, encoding="utf-8") as f:
                lines = [ln.strip() for ln in f if ln.strip()]
            source = str(path)
        else:
            raw = self._read_calibration_from_flash().decode("utf-8", errors="ignore")
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            source = "device flash"

        try:
            self._bck_at = float(lines[1])
            start = next(i for i, ln in enumerate(lines) if _is_wavelength(ln))
            wl = np.array(lines[start:start + _NUM_PIXELS], dtype=np.float64)
            norm = np.array(lines[start + _NUM_PIXELS:start + 2 * _NUM_PIXELS], dtype=np.float64)
            power = np.array(lines[start + 2 * _NUM_PIXELS:start + 3 * _NUM_PIXELS], dtype=np.float64)
            if not (len(wl) == len(norm) == len(power) == _NUM_PIXELS):
                raise ValueError(f"short calibration table ({len(wl)}/{len(norm)}/{len(power)})")
            norm[norm == 0] = 1.0
            # LR2 units store the table red->blue; flip so spectra come out ascending.
            self._flip = bool(wl[0] > wl[-1])
            if self._flip:
                wl, norm, power = wl[::-1].copy(), norm[::-1].copy(), power[::-1].copy()
            self._wavelength, self._norm_coef, self._power_coef = wl, norm, power
            log.info("Calibration loaded from %s (%.1f-%.1f nm)", source, wl[0], wl[-1])
        except (IndexError, StopIteration, ValueError) as e:
            log.warning("Calibration unavailable from %s (%s); using placeholder axis", source, e)
            self._bck_at = 1.0
            self._wavelength = np.linspace(385.0, 1089.0, _NUM_PIXELS)
            self._norm_coef = np.ones(_NUM_PIXELS)
            self._power_coef = np.ones(_NUM_PIXELS)
        self._calibration_loaded = True


def _is_wavelength(line: str) -> bool:
    try:
        return float(line) > 200.0  # nm; locates the wavelength table in the calibration blob
    except ValueError:
        return False
