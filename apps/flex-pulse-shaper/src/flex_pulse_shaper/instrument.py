"""The pulse shaper as a FLEX instrument.

In a station's flex.toml::

    [instruments.slm]
    driver = "jenoptik.slm_s640d"

    [instruments.spectrometer]
    driver = "aseq.spectrometer"

    [instruments.shaper]
    driver = "pulse_shaper"
    uses = { slm = "slm", spectrometer = "spectrometer" }

or, with no hardware, just::

    [instruments.shaper]
    driver = "pulse_shaper"
    simulate = true

:class:`PulseShaper` is a composite instrument around a :class:`~flex_pulse_shaper.rig.Rig`:
it owns the SLM and the spectrometer, so everything that changes them goes
through it. Its operations are the rig's, in plain data (lists, not arrays),
plus :meth:`apply_phase` and :meth:`apply_shape_spec` for runs that want a
shape without the GUI. The desktop app connects to it when FLEX is running
(see :mod:`flex_pulse_shaper.station`).

Calibrations are only loaded from the calibration library folders
(:mod:`flex_pulse_shaper.paths`): a calibration file can carry pickled data, so
a client cannot point the station at a file of its choosing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from flex.instrument import Instrument, Numbers, limits, read, write

from . import paths
from .dualmask import MAX_LEVEL, N_PIXELS, PixelMap, StripeCalibration
from .rig import SLM, Rig, Spectrometer, load_calibration
from .shapes import SLOPE_MAX, SLOPE_WARN, PhaseSpec, ShapeSpec, design


class PulseShaper(Instrument):
    """4f pulse shaper: a dual-mask SLM and a spectrometer behind it."""

    uses = {"slm": SLM, "spectrometer": Spectrometer}

    def __init__(self, name: str = "shaper", *, slm: Any, spectrometer: Any, sim: bool = False,
                 **kwargs: Any):
        super().__init__(name, **kwargs)
        self.use(slm=slm, spectrometer=spectrometer)
        self.sim = sim
        #: where calibrations may be loaded from: the lab's library, or the shipped one when simulating
        self.library = [paths.defaults_dir(), paths.history_dir(sim=True)] if sim else \
            [paths.calibration_dir(), paths.history_dir()]
        self.rig = Rig(spectrometer, slm, *load_calibration(self.library[0]))
        self.calibration_files = {"pixelmap": str(self.library[0] / paths.PIXELMAP),
                                  "phase": str(self.library[0] / paths.phase_file("LO"))}
        self.rig.high = {m: bool(slm.is_high_voltage(m)) for m in "AB"}

        self.add_parameter("exposure", getter=lambda: spectrometer.exposure_ms,
                           setter=self.set_exposure, unit="ms", vals=Numbers(0.01, 60_000),
                           doc="Spectrometer exposure")
        self.add_parameter("temperature_a", getter=lambda: slm.temperature("A"), unit="°C",
                           doc="SLM mask A temperature")
        self.add_parameter("temperature_b", getter=lambda: slm.temperature("B"), unit="°C",
                           doc="SLM mask B temperature")

    @classmethod
    def simulated(cls, name: str = "shaper", **options: Any) -> PulseShaper:
        """The shaper with the simulator's SLM and spectrometer, sharing one optical model."""
        from .rig import connect_slm, connect_spectrometer
        from .sim import SimWorld

        world = SimWorld()
        spectrometer = connect_spectrometer(world, options.pop("exposure_ms", 1.5))
        return cls(name, slm=connect_slm(world), spectrometer=spectrometer, sim=True, **options)

    # -- reading ------------------------------------------------------------------------

    @read
    def wavelength(self) -> list[float]:
        """Wavelength of every spectrometer pixel (nm)."""
        return self.rig.wavelength.tolist()

    @read
    @limits(avg=(1, 1000))
    def spectrum(self, avg: int = 1, settle: bool = False) -> list[float]:
        """A spectrum (counts per pixel, dark-subtracted), averaged ``avg`` times. ``settle``
        waits for the liquid crystal after an SLM change and drops one frame first."""
        return self.rig.spectrum(int(avg), settle=bool(settle)).tolist()

    @read
    def stripe_wavelengths(self) -> list[float]:
        """Centre wavelength of each SLM stripe (nm), from the active stripe map."""
        return self._pixelmap().wavelength().tolist()

    @read
    def state(self) -> dict[str, Any]:
        """Levels, voltage modes, temperatures, exposure, and the active calibration."""
        rig, slm, spec = self.rig, self.rig.slm, self.rig.spec
        return {
            "levels_a": rig.levels_a.tolist(), "levels_b": rig.levels_b.tolist(), "high": dict(rig.high),
            "temperatures": [slm.temperature("A"), slm.temperature("B")],
            "exposure_ms": spec.exposure_ms, "serial": getattr(spec, "serial", None),
            "guid": getattr(slm, "guid", ""), "version": slm.version(),
            "calibration": {k: v for k, v in self.calibration_files.items() if v},
            "calibration_meta": dict(rig.cal.meta) if rig.cal is not None else None,
            "dark": rig.dark is not None, "sim": self.sim,
        }

    # -- the SLM, directly ------------------------------------------------------------------

    def set_levels(self, levels_a: Any, levels_b: Any) -> None:
        """Drive levels of every stripe of both masks (0..4095; one value sets all stripes)."""
        self.rig.set_levels(_levels(levels_a), _levels(levels_b))

    @limits(mask=("A", "B"))
    def set_mode(self, mask: str, high: bool) -> None:
        """Voltage range of one mask: LOW (0-4.5 V) or HIGH (0-8 V)."""
        self.rig.set_mode(mask, bool(high))

    def init_slm(self) -> None:
        """Every stripe to 0, both masks to LOW voltage."""
        self.rig.init_slm()

    @write
    @limits(avg=(1, 1000))
    def reference_hi(self, avg: int = 3) -> list[float]:
        """Spectrum with the SLM nearly inactive (both masks HIGH, 4095), for normalising.
        The masks' voltage modes are restored afterwards; the levels are left at 4095."""
        return self.rig.reference_hi(int(avg)).tolist()

    # -- shaping -----------------------------------------------------------------------

    def apply_shape(self, amplitude: Any, phase: Any) -> dict[str, list[int]]:
        """Field amplitude (0..1) and spectral phase (rad) per stripe, through the active
        calibration. Returns the drive levels sent."""
        amp, ph = _per_stripe(amplitude, "amplitude"), _per_stripe(phase, "phase")
        if np.any(amp < 0) or np.any(amp > 1):
            raise ValueError("amplitude must be within 0..1")
        la, lb = self.rig.apply_shape(amp, ph)
        return {"levels_a": la.tolist(), "levels_b": lb.tolist()}

    @limits(lam0=(300, 1500))
    def apply_phase(self, gdd: float = 0.0, tod: float = 0.0, fod: float = 0.0, lam0: float = 800.0,
                    sine_amp: float = 0.0, sine_tau: float = 100.0, sine_phase: float = 0.0) -> dict[str, Any]:
        """A spectral phase with full transmission: GDD (fs²), TOD (fs³), FOD (fs⁴) around
        ``lam0`` (nm), plus an optional sinusoidal phase. Refused when the phase changes by
        more than π between stripes, which the SLM cannot represent."""
        spec = PhaseSpec(lam0=lam0, gdd=gdd, tod=tod, fod=fod, sine_amp=sine_amp,
                         sine_tau=sine_tau, sine_phase=sine_phase)
        phase = spec.evaluate(self._pixelmap().wavelength())
        worst = float(np.max(np.abs(np.diff(phase)))) if phase.size > 1 else 0.0
        if worst > SLOPE_MAX:
            raise ValueError(f"the phase changes by up to {worst:.2f} rad between stripes (more than pi): "
                             "not representable; reduce the dispersion")
        self.apply_shape(np.ones(N_PIXELS), phase)
        warnings = ([f"phase slope up to {worst:.2f} rad/stripe: expect some light loss"]
                    if worst > SLOPE_WARN else [])
        return {"max_phase_step": worst, "warnings": warnings}

    def apply_shape_spec(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Apply a shape as saved by the app's Shaping tab (a preset, band, parameters and
        phase), open loop, in mask mode. Free-form formulas are not accepted here."""
        shape = ShapeSpec.from_dict(spec)
        if shape.preset == "Formula" or shape.phase.formula.strip():
            raise ValueError("formulas are only accepted in the app, not through the station")
        if shape.mode != "mask":
            raise ValueError("only mask mode can be applied open loop; output mode needs the app")
        d = design(shape, self._pixelmap().wavelength())
        if any("aliased" in w for w in d.warnings):
            raise ValueError("; ".join(d.warnings))
        self.apply_shape(d.amplitude, d.phase)
        return {"warnings": d.warnings}

    # -- spectrometer and calibration ---------------------------------------------------------

    @limits(ms=(0.01, 60_000))
    def set_exposure(self, ms: float) -> None:
        """Spectrometer exposure (ms)."""
        self.rig.spec.exposure_ms = float(ms)
        self.rig._bins_key = None

    def set_dark(self, counts: list[float] | None = None) -> None:
        """A background spectrum subtracted from every spectrum; None removes it."""
        if counts is None:
            self.rig.dark = None
            return
        dark = np.asarray(counts, dtype=float)
        if dark.shape != self.rig.wavelength.shape or not np.all(np.isfinite(dark)):
            raise ValueError(f"the background must have {self.rig.wavelength.size} finite values")
        self.rig.dark = dark

    def load_calibration(self, pixelmap: str = "", phase: str = "") -> dict[str, str]:
        """Activate a stripe map and/or phase calibration from the calibration library."""
        if pixelmap:
            self.rig.pixelmap = PixelMap.load(self._library_file(pixelmap))
            self.rig._bins_key = None
            self.calibration_files["pixelmap"] = str(self._library_file(pixelmap))
        if phase:
            self.rig.cal = StripeCalibration.load(self._library_file(phase))
            self.calibration_files["phase"] = str(self._library_file(phase))
        return dict(self.calibration_files)

    # -- safe state and lifetime -----------------------------------------------------------

    def safe(self) -> None:
        """Every stripe to 0 and both masks to LOW voltage: the SLM's off state."""
        self.rig.init_slm()

    def close(self) -> None:
        if self.sim:  # the simulator's parts are the shaper's own; the station closes real ones
            for part in self.components.values():
                part.close()

    # -- helpers -------------------------------------------------------------------------------

    def _pixelmap(self) -> PixelMap:
        if self.rig.pixelmap is None:
            raise RuntimeError("no stripe map loaded: calibrate the shaper in the app first")
        return self.rig.pixelmap

    def _library_file(self, path: str) -> Path:
        p = Path(path).resolve()
        if not any(p.parent == folder.resolve() for folder in self.library):
            raise PermissionError(f"{p.name}: calibrations are only loaded from the calibration library "
                                  f"({', '.join(str(f) for f in self.library)})")
        if not p.is_file():
            raise FileNotFoundError(f"no calibration file {p}")
        return p


def _levels(values: Any) -> np.ndarray:
    lv = np.asarray(values, dtype=float)
    if lv.ndim == 0:
        lv = np.full(N_PIXELS, float(lv))
    if lv.shape != (N_PIXELS,):
        raise ValueError(f"levels must be one value or {N_PIXELS} values")
    if not np.all(np.isfinite(lv)) or lv.min() < 0 or lv.max() > MAX_LEVEL:
        raise ValueError(f"levels must be within 0..{MAX_LEVEL}")
    return np.rint(lv).astype(np.uint16)


def _per_stripe(values: Any, what: str) -> np.ndarray:
    v = np.asarray(values, dtype=float)
    if v.shape != (N_PIXELS,) or not np.all(np.isfinite(v)):
        raise ValueError(f"{what} must be {N_PIXELS} finite values, one per stripe")
    return v
