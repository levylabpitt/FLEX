"""Simulated spectrometer + SLM for developing and testing without hardware.

The two share a :class:`SimWorld`: a broadband source (~790 nm, ~100 nm FWHM, spiky,
slowly drifting) dispersed across the SLM with a stripe->wavelength map, dual-mask
transmission cos^2((phiA - phiB)/2) per stripe, a finite extinction floor, extra loss
for steep stripe-to-stripe phase steps, and spectrometer blur + noise.

The "true" mask retardances are the factory curves scaled by s(lambda) (slightly
different from pure 1/lambda, like the real device), so a calibration run against the
simulator has something non-trivial to recover.

Interfaces mirror :class:`~flex_pulse_shaper.spectrometer.ASEQSpectrometer` and
:class:`~flex_pulse_shaper.slm.JenoptikSLM` (the methods the GUI and routines use).
"""

from __future__ import annotations

import threading
import time

import numpy as np

from .dualmask import MAX_LEVEL, N_PIXELS, PhaseCalibration

# "True" optics of the simulated rig (close to the measured lab values)
TRUE_PIXELMAP = (1011.0, -0.738, 0.0)  # wl = c0 + c1 * stripe
TRUE_SCALE = {"A": 0.932, "B": 0.943}  # s(lambda) = k * 633 / lambda
EXTINCTION = 0.015
DARK_LEVEL = 3490.0
FRAME_WORDS = 3694
ACTIVE = slice(32, 3685)


def true_stripe_wl() -> np.ndarray:
    """The lab's measured stripe map (if present) shifted by 0.5 nm, else a linear default."""
    from .dualmask import PixelMap
    from .paths import default_pixelmap

    path = default_pixelmap()
    if path.exists():
        return PixelMap.load(path).wavelength() + 0.5
    return np.polynomial.polynomial.polyval(np.arange(N_PIXELS), TRUE_PIXELMAP)


class SimWorld:
    def __init__(self, seed: int = 0):
        self.rng = np.random.default_rng(seed)
        self.lock = threading.Lock()
        self.t0 = time.monotonic()
        self.wl = np.linspace(385.0, 1089.0, ACTIVE.stop - ACTIVE.start)
        # source: asymmetric Gaussian-ish, FWHM ~100 nm, with fixed fine structure
        x = self.wl
        env = np.exp(-0.5 * ((x - 790) / np.where(x < 790, 44, 40)) ** 2)
        env += 0.06 * np.exp(-0.5 * ((x - 695) / 6) ** 2)
        fine = np.convolve(self.rng.normal(0, 1, x.size + 40), np.ones(5) / 5, "same")[20:-20]
        self.source = 15000.0 * env * np.clip(1 + 0.12 * fine, 0.5, None)  # counts per ms
        self.stripe_wl = true_stripe_wl()
        self.levels = {"A": np.zeros(N_PIXELS), "B": np.zeros(N_PIXELS)}
        self.high = {"A": False, "B": False}
        self.connected_slm = False
        lo, hi = PhaseCalibration.from_factory("LO"), PhaseCalibration.from_factory("HI")
        self.curves = {("A", False): lo.phi_a, ("B", False): lo.phi_b,
                       ("A", True): hi.phi_a, ("B", True): hi.phi_b}
        # spectrometer pixel -> stripe coordinate (stripe_wl decreasing)
        self.pix_stripe = np.interp(self.wl, self.stripe_wl[::-1], np.arange(N_PIXELS)[::-1].astype(float),
                                    left=np.nan, right=np.nan)

    def retardance(self, mask: str) -> np.ndarray:
        if self.connected_slm:
            curve, lv = self.curves[(mask, self.high[mask])], np.clip(self.levels[mask], 0, MAX_LEVEL)
        else:  # unpowered SLM = no voltage
            curve, lv = self.curves[(mask, False)], np.zeros(N_PIXELS)
        return np.interp(lv, np.arange(4096), curve) * TRUE_SCALE[mask] * 633.0 / self.stripe_wl

    def transmission(self) -> np.ndarray:
        """Per spectrometer pixel, for the current SLM state."""
        pa, pb = self.retardance("A"), self.retardance("B")
        t_stripe = (1 - EXTINCTION) * np.cos(0.5 * (pa - pb)) ** 2 + EXTINCTION
        # steep steps in the transmitted field's phase diffract light out of the shaper
        # (use arg E, not (pa+pb)/2: a 2pi wrap in one mask leaves E unchanged)
        field = 0.5 * (np.exp(1j * pa) + np.exp(1j * pb))
        step = np.angle(field[1:] * np.conj(field[:-1]))
        step = np.where(np.abs(field[1:] * field[:-1]) > 1e-3, step, 0.0)
        loss = np.ones(N_PIXELS)
        loss[1:] *= 1 - 0.12 * np.clip(np.abs(step) / np.pi, 0, 1) ** 2
        loss[:-1] *= 1 - 0.12 * np.clip(np.abs(step) / np.pi, 0, 1) ** 2
        t_stripe = t_stripe * loss
        idx = np.clip(np.floor(np.nan_to_num(self.pix_stripe, nan=-1) + 0.5).astype(int), 0, N_PIXELS - 1)
        t = t_stripe[idx]
        return np.where(np.isnan(self.pix_stripe), 1.0, t)

    def spectrum(self, exposure_ms: float) -> np.ndarray:
        with self.lock:
            t = time.monotonic() - self.t0
            drift = 1 + 0.03 * np.sin(2 * np.pi * (self.wl / 40 + t / 90))
            sig = self.source * drift * self.transmission() * exposure_ms
        sig = np.convolve(sig, np.exp(-0.5 * (np.arange(-8, 9) / 2.5) ** 2) / 6.27, "same")  # ~1 nm blur
        noise = self.rng.normal(0, 1, sig.size) * np.sqrt(30.0 ** 2 + np.clip(sig, 0, None) * 2.0)
        return sig + noise


class SimSpectrometer:
    """Mimics ASEQSpectrometer (LR2, 385-1089 nm)."""

    serial = "SIM-0001"

    def __init__(self, world: SimWorld, exposure_ms: float = 1.5, num_scans: int = 1):
        self.world = world
        self._exposure_ms = float(exposure_ms)
        self._num_scans = int(num_scans)

    @property
    def wavelength(self) -> np.ndarray:
        return self.world.wl

    @property
    def exposure_ms(self) -> float:
        return self._exposure_ms

    @exposure_ms.setter
    def exposure_ms(self, v: float) -> None:
        if v < 0.01:
            raise ValueError("exposure must be >= 0.01 ms")
        self._exposure_ms = round(v * 100) / 100

    @property
    def num_scans(self) -> int:
        return self._num_scans

    @num_scans.setter
    def num_scans(self, v: int) -> None:
        self._num_scans = int(v)

    def get_acquisition_parameters(self) -> dict:
        return {"num_of_scans": self._num_scans, "num_of_blank_scans": 0, "scan_mode": 3,
                "exposure_time_10us": round(self._exposure_ms * 100)}

    def get_raw_frame(self) -> np.ndarray:
        time.sleep(0.02 + self._exposure_ms * 1e-3 * self._num_scans)
        frame = DARK_LEVEL + self.world.rng.normal(0, 25, FRAME_WORDS)
        sig = np.mean([self.world.spectrum(self._exposure_ms) for _ in range(self._num_scans)], axis=0)
        frame[ACTIVE] += sig
        return np.clip(np.rint(frame), 0, 65535).astype(np.uint16)

    def get_spectrum(self):
        raw = self.get_raw_frame().astype(float)
        dark = (raw[15:31].mean() + raw[3686:3692].mean()) / 2
        return self.world.wl, raw[ACTIVE] - dark

    def close(self) -> None:
        pass


class SimSLM:
    """Mimics JenoptikSLM."""

    guid = "SIM0000000000001"

    def __init__(self, world: SimWorld, initialize: bool = True):
        self.world = world
        world.connected_slm = True
        if initialize:
            self.init()

    def close(self) -> None:
        self.world.connected_slm = False

    def init(self) -> None:
        with self.world.lock:
            for m in "AB":
                self.world.levels[m] = np.zeros(N_PIXELS)
                self.world.high[m] = False

    def exit_modulator(self) -> None:
        pass

    def version(self) -> dict:
        return {"major": 2, "minor": 60, "date": "2021-09-23", "text": "SLM-S640d USB (simulated)"}

    def config(self) -> dict:
        return {"number_of_displays": 2, "number_of_stripes": 640, "max_number_of_patterns": 64, "max_voltage": 4095}

    def temperature(self, sensor: str = "A") -> float:
        t = time.monotonic() - self.world.t0
        return 21.8 + 0.3 * (1 - np.exp(-t / 600)) + (0.1 if sensor.upper() == "B" else 0.0)

    def text(self, command: str) -> str:
        return "OK!"

    def set_high_voltage(self, display: str, high: bool = True) -> None:
        with self.world.lock:
            self.world.high[display.upper()] = bool(high)

    def is_high_voltage(self, display: str) -> bool:
        return self.world.high[display.upper()]

    def adc(self) -> int:
        return 0

    def direct(self, display: str, value: int) -> None:
        if not 0 <= value <= MAX_LEVEL:
            raise ValueError(f"level must be in 0..{MAX_LEVEL}")
        with self.world.lock:
            self.world.levels[display.upper()][:] = value

    def direct_stripe(self, display: str, stripe: int, value: int) -> None:
        with self.world.lock:
            self.world.levels[display.upper()][int(stripe)] = value

    def direct_pattern(self, display: str, values) -> None:
        v = np.asarray(values, dtype=float)
        if v.shape != (N_PIXELS,) or v.min() < 0 or v.max() > MAX_LEVEL:
            raise ValueError("need 640 values in 0..4095")
        time.sleep(0.002)
        with self.world.lock:
            self.world.levels[display.upper()] = np.rint(v)

    def set_levels(self, levels_a, levels_b) -> None:
        self.direct_pattern("A", levels_a)
        self.direct_pattern("B", levels_b)
