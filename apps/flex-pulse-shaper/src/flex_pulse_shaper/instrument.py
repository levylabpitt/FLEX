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

:class:`PulseShaper` is a composite instrument: it owns the SLM and the
spectrometer, so everything that changes them goes through it, and it holds
the shaper's state (levels, voltage modes, background, calibration). Its
operations take and return plain data (lists, not arrays), so they are the
same on the instrument itself and through a station. The desktop app talks
to it in both cases, through :class:`~flex_pulse_shaper.rig.Rig`.

Calibrations are only loaded from the calibration library folders
(:mod:`flex_pulse_shaper.paths`): a calibration file can carry pickled data, so
a client cannot point the station at a file of its choosing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from flex.instrument import Instrument, Numbers, limits, local, read, write

from . import paths
from .analysis import spectrum_stats
from .dualmask import MAX_LEVEL, N_PIXELS, PixelMap, StripeCalibration
from .hardware import SLM, Hardware, Spectrometer, load_calibration
from .shapes import SLOPE_MAX, SLOPE_WARN, PhaseSpec, ShapeSpec, design


class PulseShaper(Instrument):
    """4f pulse shaper: a dual-mask SLM and a spectrometer behind it."""

    uses = {"slm": SLM, "spectrometer": Spectrometer}

    def __init__(self, name: str = "shaper", *, slm: Any = None, spectrometer: Any = None,
                 sim: bool = False, **kwargs: Any):
        """``slm`` / ``spectrometer``: the parts, or None while an app has not connected
        them yet (see :meth:`attach`). In a station both are always given."""
        super().__init__(name, **kwargs)
        self.sim = sim
        #: where calibrations may be loaded from: the lab's library, or the shipped one when simulating
        self.library = [paths.defaults_dir(), paths.history_dir(sim=True)] if sim else \
            [paths.calibration_dir(), paths.history_dir()]
        self.hw = Hardware(None, None, *load_calibration(self.library[0]))
        self.calibration_files = {"pixelmap": str(self.library[0] / paths.PIXELMAP),
                                  "phase": str(self.library[0] / paths.phase_file("LO"))}
        self.use(slm=None, spectrometer=None)
        self.attach(slm=slm, spectrometer=spectrometer, initialize=False)

        self.add_parameter("exposure", getter=lambda: self._spectrometer().exposure_ms,
                           setter=self.set_exposure, unit="ms", vals=Numbers(0.01, 60_000),
                           doc="Spectrometer exposure")
        self.add_parameter("temperature_a", getter=lambda: self._slm().temperature("A"), unit="°C",
                           doc="SLM mask A temperature")
        self.add_parameter("temperature_b", getter=lambda: self._slm().temperature("B"), unit="°C",
                           doc="SLM mask B temperature")

    @local
    def attach(self, slm: Any = ..., spectrometer: Any = ..., initialize: bool = True) -> None:
        """Connect or remove a part: an app that opens the hardware itself, one piece at a
        time. ``...`` leaves a part as it is, None removes it. ``initialize``: the SLM
        was initialised on connecting (every stripe 0, LOW voltage); otherwise its voltage
        modes are read from it. Not offered through a station."""
        parts = dict(self.components)
        if spectrometer is not ...:
            parts["spectrometer"] = spectrometer
            self.hw.spec = spectrometer
            self.hw._bins_key = None
        if slm is not ...:
            parts["slm"] = slm
            self.hw.slm = slm
            if slm is not None:
                if initialize:
                    self.hw.levels_a[:] = 0
                    self.hw.levels_b[:] = 0
                    self.hw.high = {"A": False, "B": False}
                else:  # an unknown pattern on the device: mirror what can be read
                    self.hw.high = {m: bool(slm.is_high_voltage(m)) for m in "AB"}
        self.use(slm=parts.get("slm"), spectrometer=parts.get("spectrometer"))

    @classmethod
    def simulated(cls, name: str = "shaper", **options: Any) -> PulseShaper:
        """The shaper with the simulator's SLM and spectrometer, sharing one optical model."""
        from .hardware import connect_slm, connect_spectrometer
        from .sim import SimWorld

        world = SimWorld()
        spectrometer = connect_spectrometer(world, options.pop("exposure_ms", 1.5))
        return cls(name, slm=connect_slm(world), spectrometer=spectrometer, sim=True, **options)

    # -- reading ------------------------------------------------------------------------

    @read
    def wavelength(self) -> list[float]:
        """Wavelength of every spectrometer pixel (nm)."""
        self._spectrometer()
        return self.hw.wavelength.tolist()

    @read
    @limits(avg=(1, 1000))
    def spectrum(self, avg: int = 1, settle: bool = False) -> list[float]:
        """A spectrum (counts per pixel, dark-subtracted), averaged ``avg`` times. ``settle``
        waits for the liquid crystal after an SLM change and drops one frame first."""
        self._spectrometer()
        return self.hw.spectrum(int(avg), settle=bool(settle)).tolist()

    @read
    def stripe_wavelengths(self) -> list[float]:
        """Centre wavelength of each SLM stripe (nm), from the active stripe map."""
        return self._pixelmap().wavelength().tolist()

    @read
    def state(self) -> dict[str, Any]:
        """Which parts are connected, levels, voltage modes, temperatures, exposure, the
        spectrometer's range, and the active calibration."""
        hw, slm, spec = self.hw, self.hw.slm, self.hw.spec
        wl = hw.wavelength if spec is not None else None
        return {
            "spectrometer": spec is not None, "slm": slm is not None, "sim": self.sim,
            "levels_a": hw.levels_a.tolist(), "levels_b": hw.levels_b.tolist(), "high": dict(hw.high),
            "temperatures": [slm.temperature("A"), slm.temperature("B")] if slm is not None else None,
            "guid": getattr(slm, "guid", None) if slm is not None else None,
            "version": slm.version() if slm is not None else None,
            "exposure_ms": spec.exposure_ms if spec is not None else None,
            "serial": getattr(spec, "serial", None) if spec is not None else None,
            "wavelength_range": [float(wl.min()), float(wl.max())] if wl is not None else None,
            "pixelmap": list(hw.pixelmap.coeffs) if hw.pixelmap is not None else None,
            "calibration": {k: v for k, v in self.calibration_files.items() if v},
            "calibration_meta": _plain(dict(hw.cal.meta)) if hw.cal is not None else None,
            "dark": hw.dark is not None,
        }

    @read
    def phase_calibration(self) -> dict[str, Any] | None:
        """The active phase calibration's arrays, for a program on another PC that cannot
        read the station's files."""
        cal = self.hw.cal
        if cal is None:
            return None
        return {"levels_a": cal.levels_a.tolist(), "phi_a": cal.phi_a.tolist(),
                "levels_b": cal.levels_b.tolist(), "phi_b": cal.phi_b.tolist(),
                "meta": _plain(dict(cal.meta))}

    @read
    @limits(avg=(1, 100))
    def coverage(self, avg: int = 3) -> dict[str, Any]:
        """What the shaper can act on: the wavelengths of its stripes, the part that is
        calibrated, and where there is light now (measured through the SLM as it is set).
        Shaping outside the light does nothing visible; outside the calibrated part the
        result is approximate."""
        swl = self._pixelmap().wavelength()
        light = self.hw.per_stripe(self.hw.spectrum(int(avg)))
        lit = light > 0.05 * max(float(light.max()), 1e-12)
        return {
            "stripes": {"count": N_PIXELS, "nm": _span(swl),
                        "nm_per_stripe": float(np.mean(np.abs(np.diff(swl))))},
            "calibrated_nm": _span(swl[self._calibrated()]) if self._calibrated().any() else None,
            "light_nm": _span(swl[lit]) if lit.any() else None,
            "spectrometer_nm": _span(self.hw.wavelength),
            "note": "light_nm is where the spectrum is above 5 % of its peak, measured now",
        }

    @read
    @limits(avg=(1, 1000), step_nm=(0.5, 50))
    def measure(self, avg: int = 3, low: float = 0.0, high: float = 0.0,
                step_nm: float = 2.0) -> dict[str, Any]:
        """The spectrum, compact: counts averaged into ``step_nm`` bins between ``low`` and
        ``high`` nm (default: where there is light), with its peak, centroid, widths (FWHM,
        1/e², FWTM as [from, to, width] nm) and transform-limited duration (fs)."""
        wl, s = self.hw.wavelength, self.hw.spectrum(int(avg), settle=True)
        if not low or not high:
            above = np.where(s > 0.01 * max(float(s.max()), 1e-12))[0]
            lo_, hi_ = (float(wl[above].min()), float(wl[above].max())) if above.size else _span(wl)
            low, high = low or lo_ - 10, high or hi_ + 10
        edges = np.arange(min(low, high), max(low, high) + step_nm, step_nm)
        idx = np.digitize(wl, edges)
        nm, counts = [], []
        for i in range(1, len(edges)):
            sel = idx == i
            if sel.any():
                nm.append(round(float(edges[i - 1] + step_nm / 2), 3))
                counts.append(round(float(s[sel].mean()), 1))
        return {"nm": nm, "counts": counts, "stats": _plain(spectrum_stats(wl, s, (min(low, high), max(low, high))))}

    # -- the SLM, directly ------------------------------------------------------------------

    def set_levels(self, levels_a: Any, levels_b: Any) -> None:
        """Drive levels of every stripe of both masks (0..4095; one value sets all stripes)."""
        self._slm()
        self.hw.set_levels(_levels(levels_a), _levels(levels_b))

    @limits(mask=("A", "B"))
    def set_mode(self, mask: str, high: bool) -> None:
        """Voltage range of one mask: LOW (0-4.5 V) or HIGH (0-8 V)."""
        self._slm()
        self.hw.set_mode(mask, bool(high))

    def init_slm(self) -> None:
        """Every stripe to 0, both masks to LOW voltage."""
        self._slm()
        self.hw.init_slm()

    @write
    @limits(avg=(1, 1000))
    def reference_hi(self, avg: int = 3) -> list[float]:
        """Spectrum with the SLM nearly inactive (both masks HIGH, 4095), for normalising.
        The masks' voltage modes are restored afterwards; the levels are left at 4095."""
        self._slm()
        self._spectrometer()
        return self.hw.reference_hi(int(avg)).tolist()

    # -- shaping -----------------------------------------------------------------------

    def apply_shape(self, amplitude: Any, phase: Any) -> dict[str, Any]:
        """Field amplitude (0..1) and spectral phase (rad) per stripe, through the active
        calibration. Returns the drive levels sent and the masks' voltage modes."""
        amp, ph = _per_stripe(amplitude, "amplitude"), _per_stripe(phase, "phase")
        if np.any(amp < 0) or np.any(amp > 1):
            raise ValueError("amplitude must be within 0..1")
        self._slm()
        la, lb = self.hw.apply_shape(amp, ph)
        return {"levels_a": la.tolist(), "levels_b": lb.tolist(), "high": dict(self.hw.high)}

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

    def apply_transmission(self, wavelengths_nm: list[float], transmission: list[float],
                           outside: float = 1.0, gdd: float = 0.0, tod: float = 0.0,
                           fod: float = 0.0, lam0: float = 800.0) -> dict[str, Any]:
        """A transmission profile in wavelength: intensity transmission (0..1) at the given
        wavelengths, interpolated linearly between them; stripes outside their range get
        ``outside``. A step needs two points at nearly the same wavelength. An optional
        spectral phase (GDD fs², TOD fs³, FOD fs⁴ around ``lam0`` nm) is applied with it.
        Returns what was done, and warnings for parts with no light or no calibration."""
        wl_in, t_in = np.asarray(wavelengths_nm, dtype=float), np.asarray(transmission, dtype=float)
        if wl_in.ndim != 1 or wl_in.size < 2 or wl_in.shape != t_in.shape:
            raise ValueError("give at least two wavelengths and as many transmission values")
        if not (np.all(np.isfinite(wl_in)) and np.all(np.isfinite(t_in))):
            raise ValueError("wavelengths and transmission must be finite numbers")
        if t_in.min() < 0 or t_in.max() > 1 or not 0 <= outside <= 1:
            raise ValueError("transmission is intensity transmission, within 0..1")
        order = np.argsort(wl_in, kind="stable")
        swl = self._pixelmap().wavelength()
        T = np.interp(swl, wl_in[order], t_in[order], left=outside, right=outside)
        phase = PhaseSpec(lam0=lam0, gdd=gdd, tod=tod, fod=fod).evaluate(swl)
        step = float(np.max(np.abs(np.diff(phase))))
        if step > SLOPE_MAX:
            raise ValueError(f"the phase changes by up to {step:.2f} rad between stripes (more than pi): "
                             "not representable; reduce the dispersion")
        # where the light is: one spectrum at full transmission, with the same phase
        self.apply_shape(np.ones(N_PIXELS), phase)
        light = self.hw.per_stripe(self.hw.spectrum(1, settle=True))
        self.apply_shape(np.sqrt(T), phase)

        changed = T < 0.99
        lit = light > 0.05 * max(float(light.max()), 1e-12)
        passes = T > 0.05
        warnings = []
        if step > SLOPE_WARN:
            warnings.append(f"phase slope up to {step:.2f} rad/stripe: expect some light loss")
        if passes.any() and not (passes & lit).any():
            warnings.append(f"nothing that passes ({_ranges(swl, passes)}) has light: "
                            f"the light is at {_ranges(swl, lit) or 'no wavelength'}")
        elif passes.any() and (passes & lit).sum() < 0.5 * passes.sum():
            warnings.append(f"most of what passes ({_ranges(swl, passes)}) has no light: "
                            f"the light is at {_ranges(swl, lit)}")
        if (changed & ~lit).any():
            warnings.append(f"{_ranges(swl, changed & ~lit)}: reduced, but there is no light there, "
                            "so this has no visible effect")
        if (changed & lit & ~self._calibrated()).any():
            warnings.append(f"{_ranges(swl, changed & lit & ~self._calibrated())}: outside the calibrated "
                            "range, the transmission there is approximate")
        return {
            "stripes_reduced": int(changed.sum()),
            "stripes_blocked": int((T < 0.01).sum()),
            "reduced_nm": _span(swl[changed]) if changed.any() else None,
            "max_phase_step": step,
            "warnings": warnings,
        }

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
        self._spectrometer().exposure_ms = float(ms)
        self.hw._bins_key = None

    def set_dark(self, counts: list[float] | None = None) -> None:
        """A background spectrum subtracted from every spectrum; None removes it."""
        if counts is None:
            self.hw.dark = None
            return
        dark = np.asarray(counts, dtype=float)
        if dark.shape != self.hw.wavelength.shape or not np.all(np.isfinite(dark)):
            raise ValueError(f"the background must have {self.hw.wavelength.size} finite values")
        self.hw.dark = dark

    def load_calibration(self, pixelmap: str = "", phase: str = "") -> dict[str, str]:
        """Activate a stripe map and/or phase calibration from the calibration library."""
        if pixelmap:
            self.hw.pixelmap = PixelMap.load(self._library_file(pixelmap))
            self.hw._bins_key = None
            self.calibration_files["pixelmap"] = str(self._library_file(pixelmap))
        if phase:
            self.hw.cal = StripeCalibration.load(self._library_file(phase))
            self.calibration_files["phase"] = str(self._library_file(phase))
        return dict(self.calibration_files)

    # -- safe state and lifetime -----------------------------------------------------------

    def safe(self) -> None:
        """Every stripe to 0 and both masks to LOW voltage: the SLM's off state."""
        if self.hw.slm is not None:
            self.hw.init_slm()

    def close(self) -> None:
        if self.sim:  # the simulator's parts are the shaper's own; the station closes real ones
            for part in self.components.values():
                part.close()

    # -- helpers -------------------------------------------------------------------------------

    def _spectrometer(self) -> Any:
        if self.hw.spec is None:
            raise RuntimeError("no spectrometer connected")
        return self.hw.spec

    def _slm(self) -> Any:
        if self.hw.slm is None:
            raise RuntimeError("no SLM connected")
        return self.hw.slm

    def _pixelmap(self) -> PixelMap:
        if self.hw.pixelmap is None:
            raise RuntimeError("no stripe map loaded: calibrate the shaper in the app first")
        return self.hw.pixelmap

    def _calibrated(self) -> np.ndarray:
        """Stripes whose phase was measured on both masks (the rest use the factory model)."""
        meta = self.hw.cal.meta if self.hw.cal is not None else {}
        if "measured_a" not in meta or "measured_b" not in meta:
            return np.zeros(N_PIXELS, dtype=bool)
        return np.asarray(meta["measured_a"], dtype=bool) & np.asarray(meta["measured_b"], dtype=bool)

    def _library_file(self, path: str) -> Path:
        p = Path(path).resolve()
        if not any(p.parent == folder.resolve() for folder in self.library):
            raise PermissionError(f"{p.name}: calibrations are only loaded from the calibration library "
                                  f"({', '.join(str(f) for f in self.library)})")
        if not p.is_file():
            raise FileNotFoundError(f"no calibration file {p}")
        return p


def _span(values: np.ndarray) -> list[float]:
    return [round(float(np.min(values)), 2), round(float(np.max(values)), 2)]


def _ranges(wavelengths: np.ndarray, mask: np.ndarray) -> str:
    """The wavelength ranges of the stripes in ``mask``, e.g. "540-682 nm, 888-1011 nm".
    Gaps of a few stripes are closed: they are noise, not structure."""
    order = np.argsort(wavelengths)
    wl, idx = wavelengths[order], np.flatnonzero(mask[order])
    if idx.size == 0:
        return ""
    runs = [[idx[0], idx[0]]]
    for i in idx[1:]:
        if i - runs[-1][1] <= 3:
            runs[-1][1] = i
        else:
            runs.append([i, i])
    return ", ".join(f"{wl[a]:.0f}-{wl[b]:.0f} nm" for a, b in runs)


def _plain(value: Any) -> Any:
    """JSON-safe: tuples to lists, NaN to None."""
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, float):
        return None if not np.isfinite(value) else round(value, 4)
    return value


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
