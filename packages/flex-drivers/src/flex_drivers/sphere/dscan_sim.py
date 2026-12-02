"""A simulated Sphere d-scan, with the interface of ``dscanpy.DScan``.

It stands in for the device in :meth:`flex_drivers.sphere.dscan.DScan.simulated`,
in tests and in apps, so that everything built on the d-scan can be developed
without the hardware or Sphere's library.

The physics is real enough to test procedures on:

* a Ti:sapphire-like pulse: Gaussian spectrum at 800 nm, 60 nm FWHM (about
  15.7 fs transform limited), with a chirp the wedges compensate
  (GDD -90 fs², TOD +100 fs³);
* the wedges add BK7 glass (Sellmeier dispersion) in proportion to the insertion;
  the stage travels 0 to 95 mm (a d-Micro's range), which inserts 0 to 4 mm of
  glass, and the shortest pulse is near the middle; moves take the time the
  speed gives (up to 4.17 mm/s of stage), times ``time_scale``;
* a shutter like the d-Micro's: closing it parks the stage on the beam block,
  moves and scans are refused while it is closed, opening it brings the stage back;
* an SHG spectrometer (350-480 nm) and, optionally, a linear one (600-1000 nm),
  1024 pixels each, with counts that scale with the integration time, noise and
  a dark offset;
* the d-scan trace is the SHG spectrum |FT(E(t)²)|² at every insertion;
* a retrieval returns the true field at the insertion of maximum SHG, with a
  little noise, and a polynomial fit of its phase.

Measurements take a few milliseconds per position, so tests stay fast.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import IntEnum

import numpy as np

C_NM_FS = 299.792458  # speed of light, nm/fs

#: The simulated pulse and wedges.
CENTER_NM = 800.0
FWHM_NM = 60.0
GDD_FS2 = -90.0  # the pulse's own chirp, which the glass compensates
TOD_FS3 = 100.0
FULL_RANGE_MM = (0.0, 4.0)  # mm of glass inserted
STAGE_MM_PER_INSERTION_MM = 23.75  # the "stage" unit: stage travel per mm of glass (0-95 mm)
MAX_STAGE_SPEED_MM_S = 4.1674634198878975
MIN_STAGE_SPEED_MM_S = 2.0190416165496966e-05
SECONDS_PER_POSITION = 0.003

# BK7 Sellmeier coefficients (Schott), wavelength in micrometres
_B = (1.03961212, 0.231792344, 1.01046945)
_C = (0.00600069867, 0.0200179144, 103.560653)

# one absolute angular-frequency grid (rad/fs) for both the fundamental and the SHG
_N = 4096
_W_MAX = 8.0
_W = np.arange(_N) * (_W_MAX / _N)
_W0 = 2 * np.pi * C_NM_FS / CENTER_NM
_DT = 2 * np.pi / _W_MAX  # fs per time sample


class Unit(IntEnum):
    """Mirrors ``dscanpy.types.DScanCompressorPositionUnit``."""

    CompressorPosition = 0
    MaterialInsertion = 1


class Status(IntEnum):
    """Mirrors ``dscanpy.types.DScanMeasurementStatus``."""

    Completed = 0
    Cancelled = 1
    TimedOut = 2


class PhaseFitSettings:
    """Mirrors ``dscanpy.types.DScanPhaseFitSettings``."""

    def __init__(self, order: int, wavelength0_nm: float, noise_threshold_fraction: float) -> None:
        self.order = order
        self.wavelength0_nm = wavelength0_nm
        self.noise_threshold_fraction = noise_threshold_fraction


@dataclass
class MeasMetadata:
    linear_int_time_ms: float
    linear_num_averages: int
    shg_int_time_ms: float
    shg_num_averages: int
    hardware_trigger: bool
    timestamp: datetime
    scan_duration_s: int
    max_shg_position_mm: float
    center_wavelength_nm: float
    tl_pulse_width_fs: float


@dataclass
class RetMetadata:
    error: float
    max_shg_position_mm: float
    center_wavelength_nm: float
    relative_peak_power: float
    pulse_width_fs: float
    tl_pulse_width_fs: float


# -- the optics ---------------------------------------------------------------------------


def _bk7_index(wavelength_nm: np.ndarray) -> np.ndarray:
    lam2 = (np.asarray(wavelength_nm, float) / 1000.0) ** 2
    n2 = 1.0 + sum(b * lam2 / (lam2 - c) for b, c in zip(_B, _C, strict=True))
    return np.sqrt(n2)


def _amplitude() -> np.ndarray:
    """Field amplitude on the frequency grid: a Gaussian intensity spectrum in wavelength."""
    amp = np.zeros(_N)
    pos = _W > 0
    wl = 2 * np.pi * C_NM_FS / _W[pos]
    intensity = np.exp(-4 * np.log(2) * ((wl - CENTER_NM) / FWHM_NM) ** 2)
    intensity[(wl < 500) | (wl > 1300)] = 0.0
    amp[pos] = np.sqrt(intensity)
    return amp


_AMP = _amplitude()
_LIT = _AMP > 1e-4


def _glass_phase(insertion_mm: float) -> np.ndarray:
    """Phase (rad) of ``insertion_mm`` of BK7, without its constant and linear parts."""
    phase = np.zeros(_N)
    wl = 2 * np.pi * C_NM_FS / _W[_LIT]
    phase[_LIT] = _bk7_index(wl) * _W[_LIT] * insertion_mm * 1e6 / C_NM_FS
    dw = _W[_LIT] - _W0
    a1, a0 = np.polyfit(dw, phase[_LIT], 1, w=_AMP[_LIT] ** 2)  # the group delay moves the pulse only
    phase[_LIT] -= a0 + a1 * dw
    return phase


def _own_phase() -> np.ndarray:
    dw = _W - _W0
    return np.where(_LIT, GDD_FS2 / 2 * dw**2 + TOD_FS3 / 6 * dw**3, 0.0)


_OWN = _own_phase()


def field(insertion_mm: float) -> np.ndarray:
    """The pulse's spectral field after ``insertion_mm`` of glass."""
    return _AMP * np.exp(1j * (_OWN + _glass_phase(insertion_mm)))


def _time_field(spectral: np.ndarray) -> np.ndarray:
    return np.fft.fftshift(np.fft.ifft(spectral))


def _fwhm(x: np.ndarray, y: np.ndarray) -> float:
    above = np.where(y >= 0.5 * y.max())[0]
    if above.size == 0:
        return float("nan")
    i, j = above[0], above[-1]

    def edge(a: int, b: int) -> float:  # linear interpolation of the half-maximum crossing
        ya, yb = y[a], y[b]
        return x[a] + (0.5 * y.max() - ya) * (x[b] - x[a]) / (yb - ya) if yb != ya else x[a]

    left = edge(i - 1, i) if i > 0 else x[i]
    right = edge(j, j + 1) if j + 1 < len(y) else x[j]
    return float(right - left)


def pulse(insertion_mm: float) -> tuple[np.ndarray, np.ndarray]:
    """Time axis (fs) and intensity of the pulse after ``insertion_mm`` of glass."""
    e = _time_field(field(insertion_mm))
    t = (np.arange(_N) - _N // 2) * _DT
    return t, np.abs(e) ** 2


def pulse_width_fs(insertion_mm: float) -> float:
    t, i = pulse(insertion_mm)
    return _fwhm(t, i)


def tl_pulse_width_fs() -> float:
    t = (np.arange(_N) - _N // 2) * _DT
    return _fwhm(t, np.abs(_time_field(_AMP)) ** 2)


def relative_peak_power(insertion_mm: float) -> float:
    """Peak intensity relative to the transform limit (1 at best compression)."""
    return float(pulse(insertion_mm)[1].max() / (np.abs(_time_field(_AMP)) ** 2).max())


def residual_gdd_fs2(insertion_mm: float) -> float:
    """The pulse's GDD at 800 nm after ``insertion_mm`` of glass: its own plus the glass."""
    dw = _W[_LIT] - _W0
    phase = _OWN[_LIT] + _glass_phase(insertion_mm)[_LIT]
    coeffs = np.polyfit(dw, phase, 4, w=_AMP[_LIT] ** 2)
    return float(2 * coeffs[-3])


def shg_spectrum(insertion_mm: float) -> np.ndarray:
    """SHG intensity on the frequency grid."""
    e = np.fft.ifft(field(insertion_mm))
    return np.abs(np.fft.fft(e**2)) ** 2


# -- the device ------------------------------------------------------------------------


class SimSpectrometer:
    """One of the d-scan's spectrometers."""

    def __init__(self, device: SimDScanDevice, kind: str, range_nm: tuple[float, float], gain: float):
        self._device = device
        self.kind = kind
        self._wl = np.linspace(range_nm[0], range_nm[1], 1024)
        self._range = range_nm
        self._retrieval = range_nm
        self._gain = gain
        self._int_ms = 10.0
        self._avg = 1
        self._cancel = threading.Event()

    full_wavelength_range_nm = property(lambda self: self._range)
    min_full_wavelength_nm = property(lambda self: self._range[0])
    max_full_wavelength_nm = property(lambda self: self._range[1])
    num_wavelengths = property(lambda self: self._wl.size)
    wavelengths_nm = property(lambda self: self._wl.copy())
    min_integration_time_ms = property(lambda self: 0.1)
    max_integration_time_ms = property(lambda self: 5000.0)
    min_num_averages = property(lambda self: 1)
    max_num_averages = property(lambda self: 100)

    @property
    def retrieval_wavelength_range_nm(self) -> tuple[float, float]:
        return self._retrieval

    @retrieval_wavelength_range_nm.setter
    def retrieval_wavelength_range_nm(self, new_range_nm: tuple[float, float]) -> None:
        lo, hi = sorted(new_range_nm)
        if lo < self._range[0] or hi > self._range[1]:
            raise ValueError(f"{self.kind} range must lie within {self._range} nm")
        self._retrieval = (float(lo), float(hi))

    min_wavelength_nm = property(lambda self: self._retrieval[0])
    max_wavelength_nm = property(lambda self: self._retrieval[1])

    @property
    def integration_time_ms(self) -> float:
        return self._int_ms

    @integration_time_ms.setter
    def integration_time_ms(self, ms: float) -> None:
        self._int_ms = float(ms)
        self._device._dark_needed = True

    @property
    def num_averages(self) -> int:
        return self._avg

    @num_averages.setter
    def num_averages(self, n: int) -> None:
        self._avg = int(n)
        self._device._dark_needed = True

    def _signal(self, insertion_mm: float) -> np.ndarray:
        """Noise-free counts (above the dark level) at ``insertion_mm``."""
        if self.kind == "linear":
            spectral = _AMP**2
            x = 2 * np.pi * C_NM_FS / self._wl  # rad/fs of each pixel
        else:
            spectral = shg_spectrum(insertion_mm) / self._device._shg_peak
            x = 2 * np.pi * C_NM_FS / self._wl
        return np.interp(x, _W, spectral) * self._gain * self._int_ms

    def _read(self, insertion_mm: float, shutter_closed: bool) -> np.ndarray:
        signal = np.zeros(self._wl.size) if shutter_closed else self._signal(insertion_mm)
        rng = self._device._rng
        frames = [signal + self._device.DARK + rng.normal(0, 6.0, signal.size)
                  + rng.normal(0, 1, signal.size) * np.sqrt(np.clip(signal, 0, None)) for _ in range(self._avg)]
        counts = np.mean(frames, axis=0)
        if self._device._has_dark:
            counts = counts - self._device.DARK
        return counts

    def measure(self) -> tuple[np.ndarray, Status]:
        self._cancel.clear()
        time.sleep(min(self._int_ms * self._avg / 1000, 0.05))
        if self._cancel.is_set():
            return np.zeros(self._wl.size), Status.Cancelled
        d = self._device
        return self._read(d._insertion, d.compressor._shutter_closed), Status.Completed

    def cancel_measurement(self) -> None:
        self._cancel.set()


class SimCompressor:
    """The d-scan's glass wedges, positioned in the device's unit."""

    def __init__(self, device: SimDScanDevice):
        self._device = device
        self._speed = MAX_STAGE_SPEED_MM_S  # mm/s of stage
        self._shutter_closed = False
        self._scan = (FULL_RANGE_MM, 128)

    def _to_unit(self, insertion_mm: float) -> float:
        return insertion_mm * (STAGE_MM_PER_INSERTION_MM if self._device._unit == Unit.CompressorPosition else 1.0)

    def _to_insertion(self, value_mm: float) -> float:
        return value_mm / (STAGE_MM_PER_INSERTION_MM if self._device._unit == Unit.CompressorPosition else 1.0)

    has_shutter = property(lambda self: True)
    shutter_is_closed = property(lambda self: self._shutter_closed)

    def close_shutter(self) -> None:
        self._shutter_closed = True

    def open_shutter(self) -> None:
        self._shutter_closed = False

    def _speed_scale(self) -> float:  # unit speed per stage speed
        return 1.0 if self._device._unit == Unit.CompressorPosition else 1.0 / STAGE_MM_PER_INSERTION_MM

    speed_range_mm_s = property(lambda self: (MIN_STAGE_SPEED_MM_S * self._speed_scale(),
                                              MAX_STAGE_SPEED_MM_S * self._speed_scale()))
    min_speed_mm_s = property(lambda self: self.speed_range_mm_s[0])
    max_speed_mm_s = property(lambda self: self.speed_range_mm_s[1])

    @property
    def speed_mm_s(self) -> float:
        return self._speed * self._speed_scale()

    @speed_mm_s.setter
    def speed_mm_s(self, v: float) -> None:
        lo, hi = self.speed_range_mm_s
        if not lo * (1 - 1e-9) <= v <= hi * (1 + 1e-9):
            raise ValueError("speed out of range")
        self._speed = float(v) / self._speed_scale()

    def _refuse_if_shut(self) -> None:
        if self._shutter_closed:
            raise RuntimeError("the shutter is closed: open it before moving the stage or measuring")

    @property
    def full_position_range_mm(self) -> tuple[float, float]:
        return (self._to_unit(FULL_RANGE_MM[0]), self._to_unit(FULL_RANGE_MM[1]))

    min_full_position_mm = property(lambda self: self.full_position_range_mm[0])
    max_full_position_mm = property(lambda self: self.full_position_range_mm[1])

    @property
    def scan_position_range(self) -> tuple[tuple[float, float], int]:
        (lo, hi), n = self._scan
        return (self._to_unit(lo), self._to_unit(hi)), n

    @scan_position_range.setter
    def scan_position_range(self, value: tuple[tuple[float, float], int]) -> None:
        (lo, hi), n = value
        lo, hi = self._to_insertion(lo), self._to_insertion(hi)
        if lo < FULL_RANGE_MM[0] - 1e-9 or hi > FULL_RANGE_MM[1] + 1e-9 or lo >= hi:
            raise ValueError("scan range outside the compressor's range")
        self._scan = ((float(lo), float(hi)), int(n))

    min_scan_position_mm = property(lambda self: self.scan_position_range[0][0])
    max_scan_position_mm = property(lambda self: self.scan_position_range[0][1])
    num_scan_positions = property(lambda self: self._scan[1])

    @property
    def scan_positions_mm(self) -> np.ndarray:
        (lo, hi), n = self.scan_position_range
        return np.linspace(lo, hi, n)

    @property
    def position_mm(self) -> float:
        return self._to_unit(self._device._insertion)

    def move_to(self, new_position_mm: float) -> None:
        self._refuse_if_shut()
        target = self._to_insertion(new_position_mm)
        if not FULL_RANGE_MM[0] - 1e-9 <= target <= FULL_RANGE_MM[1] + 1e-9:
            raise ValueError("position outside the compressor's range")
        start = self._device._insertion
        stage_travel = abs(target - start) * STAGE_MM_PER_INSERTION_MM
        duration = stage_travel / self._speed * self._device.time_scale
        began = time.monotonic()
        while True:  # the stage moves at constant speed, so procedures can follow it
            f = 1.0 if duration <= 0 else min((time.monotonic() - began) / duration, 1.0)
            self._device._insertion = start + (target - start) * f
            if f >= 1.0:
                break
            time.sleep(min(0.01, duration))
        self._device._insertion = float(target)


class SimMeas:
    """A simulated d-scan measurement (``dscanpy.DScanMeas``)."""

    def __init__(self, device: SimDScanDevice, positions: np.ndarray, insertions: np.ndarray,
                 linear: np.ndarray, trace: np.ndarray, duration_s: float):
        self._device = device
        self.positions = positions
        self._insertions = insertions
        self._linear_spectrum = linear
        self.shg_trace = trace
        self.linear_wavelengths_nm = device._linear.wavelengths_nm
        self.shg_wavelengths_nm = device.shg.wavelengths_nm
        self.serial_number = device.serial_number
        self.product_name = device.product_name
        best = int(np.argmax(trace.sum(axis=1)))
        self._best = best
        spectrum = (linear if linear is not None else device._linear._read(insertions[best], False)).clip(0)
        nu = C_NM_FS / self.linear_wavelengths_nm
        lin = device._linear if linear is not None else None
        self.metadata = MeasMetadata(
            lin.integration_time_ms if lin else 0.0, lin.num_averages if lin else 0,
            device.shg.integration_time_ms, device.shg.num_averages, False,
            datetime.now(UTC), int(round(duration_s)), float(positions[best]),
            float(C_NM_FS / (np.sum(nu * spectrum) / max(spectrum.sum(), 1e-12))), tl_pulse_width_fs())

    @property
    def linear_spectrum(self) -> np.ndarray:
        if self._linear_spectrum is None:
            raise RuntimeError("this d-scan has no linear spectrometer")
        return self._linear_spectrum

    position_range_mm = property(lambda self: (float(self.positions[0]), float(self.positions[-1])))
    num_positions = property(lambda self: len(self.positions))

    def retrieve(self, n_iterations: int) -> SimRet:
        time.sleep(min(n_iterations * 0.0002, 0.5))
        return SimRet(self, self._device.retrieval_reference_position_mm
                      if self._device._reference is not None else float(self.positions[self._best]),
                      self._device.phase_fit_settings)


class SimRet:
    """A simulated retrieval (``dscanpy.DScanRet``): the true field at the reference position."""

    def __init__(self, meas: SimMeas, reference_mm: float, fit: PhaseFitSettings):
        self.measurement = meas
        self.reference_position_mm = reference_mm
        self.can_set_reference_position = True
        device = meas._device
        insertion = device.compressor._to_insertion(reference_mm)
        rng = device._rng
        wl = meas.linear_wavelengths_nm
        w = 2 * np.pi * C_NM_FS / wl
        spectral = field(insertion)
        phase_grid = np.unwrap(np.angle(np.where(_LIT, spectral, 1)))
        intensity = np.interp(w, _W, np.abs(spectral) ** 2)
        phase = np.interp(w, _W, phase_grid) + rng.normal(0, 0.02, wl.size)
        lit = intensity > fit.noise_threshold_fraction * intensity.max()
        dw = w - _W0
        if lit.sum() > 3:  # remove the constant and linear parts, as a retrieval does
            a1, a0 = np.polyfit(dw[lit], phase[lit], 1, w=intensity[lit])
            phase = phase - (a0 + a1 * dw)
        self.linear_spectrum_intensity = intensity / max(intensity.max(), 1e-12)
        self.linear_spectrum_phase = np.where(lit, phase, 0.0)
        self.linear_spectrum = (self.linear_spectrum_intensity, self.linear_spectrum_phase)

        wl0 = fit.wavelength0_nm if fit.wavelength0_nm > 0 else meas.metadata.center_wavelength_nm
        w0 = 2 * np.pi * C_NM_FS / wl0
        x = w[lit] - w0
        order = max(int(fit.order), 0)
        poly = np.polyfit(x, phase[lit], order, w=intensity[lit]) if lit.sum() > order else np.zeros(order + 1)
        factorial = np.cumprod([1, *range(1, order + 1)])
        self.phase_fit_result = (float(wl0), [float(c * f) for c, f in zip(poly[::-1], factorial, strict=True)])
        self.fitted_phase = np.where(lit, np.polyval(poly, w - w0), 0.0)
        self.phase_fit_settings = fit

        t, p = pulse(insertion)
        keep = np.abs(t) <= 250
        tl = np.abs(_time_field(_AMP)) ** 2
        self.time = t[keep]
        self.pulse_intensity = p[keep] / tl.max()
        self.tl_pulse_intensity = tl[keep] / tl.max()
        self.num_time = int(keep.sum())
        self.shg_trace = meas.shg_trace / max(meas.shg_trace.max(), 1e-12)
        self.corrected_measured_shg_trace = self.shg_trace + rng.normal(0, 0.005, self.shg_trace.shape)
        self.linear_retrieval_wavelength_range_nm = device._linear.retrieval_wavelength_range_nm
        self.shg_retrieval_wavelength_range_nm = device.shg.retrieval_wavelength_range_nm
        self.metadata = RetMetadata(
            float(0.01 + abs(rng.normal(0, 0.005))), float(meas.metadata.max_shg_position_mm),
            float(meas.metadata.center_wavelength_nm), relative_peak_power(insertion),
            pulse_width_fs(insertion), tl_pulse_width_fs())


class _Missing:
    """A part the device does not have: any use of it fails, as with the real library."""

    def __init__(self, what: str):
        self._what = what

    def __getattr__(self, name: str):
        raise RuntimeError(f"this d-scan has no {self._what}")


class SimDScanDevice:
    """A simulated d-scan with the interface of ``dscanpy.DScan``."""

    DARK = 480.0  # dark counts of both spectrometers

    def __init__(self, serial_number: str = "SIM-DSCAN", unit: int = Unit.MaterialInsertion, seed: int = 0,
                 linear: bool = True, time_scale: float = 1.0):
        """``time_scale``: moves take this fraction of the real time (tests use a small one)."""
        self.time_scale = float(time_scale)
        self.serial_number = serial_number
        self.product_name = "d-scan (simulated)"
        self.simulated = True
        self._unit = Unit(int(unit))
        self._rng = np.random.default_rng(seed)
        self._connected = False
        self._insertion = 0.5
        self._has_dark = False
        self._dark_needed = True
        self._reference: float | None = None
        self._cancel = threading.Event()
        self.phase_fit_settings = PhaseFitSettings(4, 0.0, 0.05)
        self.hardware_trigger = False
        self.compressor = SimCompressor(self)
        self._linear = SimSpectrometer(self, "linear", (600.0, 1000.0), gain=4000.0)
        self.linear = self._linear if linear else _Missing("linear spectrometer")
        self.shg = SimSpectrometer(self, "shg", (350.0, 480.0), gain=3000.0)
        self._shg_peak = max(shg_spectrum(i).max() for i in np.linspace(*FULL_RANGE_MM, 41))

    # -- connection ---------------------------------------------------------------

    @classmethod
    def get_library_version(cls) -> str:
        return "simulation"

    def connect(self) -> None:
        self._connected = True

    def try_connect(self) -> bool:
        self._connected = True
        return True

    def disconnect(self) -> None:
        self._connected = False

    is_connected = property(lambda self: self._connected)
    is_calibrated = property(lambda self: True)

    @property
    def compressor_unit(self) -> Unit:
        return self._unit

    @compressor_unit.setter
    def compressor_unit(self, unit: int) -> None:
        self._unit = Unit(int(unit))

    # -- dark ------------------------------------------------------------------------

    needs_dark = property(lambda self: self._dark_needed)
    has_measured_dark = property(lambda self: self._has_dark)

    def measure_dark(self) -> None:
        time.sleep(0.01)
        self._has_dark = True
        self._dark_needed = False

    def clear_dark(self) -> None:
        self._has_dark = False

    # -- retrieval settings -------------------------------------------------------------

    can_set_retrieval_reference_position = property(lambda self: True)

    @property
    def retrieval_reference_position_mm(self) -> float:
        return self._reference if self._reference is not None else self.compressor.position_mm

    @retrieval_reference_position_mm.setter
    def retrieval_reference_position_mm(self, value: float) -> None:
        self._reference = float(value)

    # -- d-scan ---------------------------------------------------------------------------

    def measure(self) -> tuple[SimMeas, Status]:
        """A full scan: SHG spectrum at every scan position."""
        self.compressor._refuse_if_shut()
        self._cancel.clear()
        started = time.monotonic()
        positions = self.compressor.scan_positions_mm
        insertions = np.array([self.compressor._to_insertion(p) for p in positions])
        rows = []
        for insertion in insertions:
            if self._cancel.is_set():
                return None, Status.Cancelled
            time.sleep(SECONDS_PER_POSITION)
            self._insertion = float(insertion)
            rows.append(self.shg._read(insertion, self.compressor._shutter_closed))
        linear = (self._linear._read(self._insertion, self.compressor._shutter_closed)
                  if self.linear is self._linear else None)
        meas = SimMeas(self, positions, insertions, linear, np.array(rows), time.monotonic() - started)
        return meas, Status.Completed

    def cancel_measurement(self) -> None:
        self._cancel.set()

    # -- for tests and procedures ------------------------------------------------------

    def peak_intensity(self) -> float:
        """Peak power relative to the transform limit at the present insertion (1 at best
        compression): a stand-in for a signal that depends on compression, such as a
        two-photon detector read by a lock-in."""
        return relative_peak_power(self._insertion)

    def best_insertion_mm(self) -> float:
        """The insertion (mm of glass) of the shortest pulse."""
        grid = np.linspace(*FULL_RANGE_MM, 161)
        return float(grid[int(np.argmax([relative_peak_power(i) for i in grid]))])
