"""Sphere Ultrafast Photonics d-scan, through Sphere's ``dscanpy`` package.

A d-scan measures an ultrashort pulse by scanning glass wedges through it (the
compressor) and recording the second-harmonic spectrum at each insertion; a
retrieval turns that trace into the pulse's spectral phase and its shape in
time. The device has the wedges on a stage, an SHG spectrometer, and on some
models a linear spectrometer and a shutter (on a d-Micro, the stage moved past
its range onto a beam block).

``dscanpy`` is Sphere's proprietary package. It is not on PyPI and must not be
copied into this repository: install it on each PC from the file Sphere
provides, ``pip install dscanpy-<version>-py3-none-any.whl``. It is imported
only when connecting to real hardware, so :meth:`DScan.simulated` and the tests
work without it.

Positions are in mm of stage travel by default, as Sphere recommends (0 to 95 mm
on a d-Micro); ``unit="insertion"`` gives mm of glass instead.

Scans, retrievals and long moves take seconds to minutes. They run on a thread
inside the instrument: :meth:`DScan.start_scan`, :meth:`DScan.start_retrieval`
and :meth:`DScan.start_move` return at once, :meth:`DScan.task` reports progress, :meth:`DScan.cancel` stops them,
and while one runs the operations that would touch the device are refused.
That keeps a station's queue free, so an abort and the safe state still work.
"""

from __future__ import annotations

import math
import threading
import time
from datetime import datetime
from typing import Any

import numpy as np

from flex.instrument import Instrument, Numbers, limits, read

INSTALL = ("The d-scan needs Sphere's dscanpy package, which is not on PyPI. Install it from "
           "the file Sphere provides: pip install dscanpy-<version>-py3-none-any.whl")

_SPECTROMETERS = ("linear", "shg")


class DScan(Instrument):
    """Sphere d-scan: glass-wedge compressor, SHG (and linear) spectrometer, pulse retrieval."""

    def __init__(self, name: str = "dscan", serial_number: str = "", *, unit: str = "stage",
                 linear: bool | None = None, device: Any = None, **kwargs: Any):
        """``unit``: positions in mm of stage travel ("stage", the default) or of glass
        inserted ("insertion"). ``linear``: whether the device has a linear spectrometer (None: ask the
        device). ``device``: an object with ``dscanpy.DScan``'s interface to use instead
        of the hardware (the simulation, or a test's fake). ``serial_number``: empty for
        the first device found."""
        super().__init__(name, **kwargs)
        if unit not in ("insertion", "stage"):
            raise ValueError('unit must be "insertion" or "stage"')
        self.unit = unit
        self._owns_device = device is None
        self._device = device if device is not None else _open_device(serial_number, unit)
        if device is not None:
            self._set_unit(unit)
            if not self._device.is_connected:
                self._device.connect()
        self._address = f"dscan://{self._device.serial_number}"
        self.has_linear = _has_linear(self._device) if linear is None else bool(linear)
        self._lock = threading.RLock()  # one caller at a time on the device
        self._task: dict[str, Any] = {"id": 0, "kind": None, "status": "idle", "target_mm": None, "started": None,
                                      "finished": None, "expected_s": 0.0, "error": None}
        self._thread: threading.Thread | None = None
        self._discard_retrieval = False
        self._meas: Any = None
        self._ret: Any = None
        self._cache: dict[str, Any] = {}
        self._refresh_cache()

        self.add_parameter("position", getter=lambda: self._cached_or_read("position_mm", self._position),
                           setter=self.move_to, unit="mm", doc="Compressor position, in the chosen unit")
        self.add_parameter("speed", getter=lambda: self._cached_or_read("speed_mm_s", self._speed),
                           setter=self.set_speed, unit="mm/s", doc="Compressor speed")
        if self.has_linear:
            self.add_parameter("linear_integration",
                               getter=lambda: self._cached_or_read("linear", lambda: self._spec_state("linear"))[
                                   "integration_ms"],
                               setter=lambda ms: self.set_integration("linear", ms=ms), unit="ms",
                               vals=Numbers(0, math.inf), doc="Linear spectrometer integration time")
        self.add_parameter("shg_integration",
                           getter=lambda: self._cached_or_read("shg", lambda: self._spec_state("shg"))[
                               "integration_ms"],
                           setter=lambda ms: self.set_integration("shg", ms=ms), unit="ms",
                           vals=Numbers(0, math.inf), doc="SHG spectrometer integration time")

    @classmethod
    def simulated(cls, name: str = "dscan", **options: Any) -> DScan:
        """The d-scan with a simulated device: a chirped Ti:sapphire-like pulse and BK7 wedges
        over 95 mm of stage travel (see :mod:`flex_drivers.sphere.dscan_sim`). Without a
        linear spectrometer unless ``linear=True``."""
        from flex_drivers.sphere.dscan_sim import SimDScanDevice

        options.pop("serial_number", None)
        linear = bool(options.pop("linear", False))
        time_scale = float(options.pop("time_scale", 1.0))
        return cls(name, device=SimDScanDevice(linear=linear, time_scale=time_scale), linear=linear, **options)

    # -- reading ---------------------------------------------------------------------

    def idn(self) -> dict[str, str | None]:
        """Vendor, product and serial number."""
        return {"vendor": "Sphere Ultrafast Photonics", "model": self._cache.get("product"),
                "serial": self._cache.get("serial"), "firmware": None}

    @read
    def state(self) -> dict[str, Any]:
        """Everything about the device: connection, compressor position and ranges, scan
        range, shutter, dark, both spectrometers' settings, and the background task. While
        a scan or retrieval runs, the device values are the last ones read before it."""
        if not self._busy():
            self._refresh_cache()
        return {**self._cache, "task": self.task()}

    @read
    def task(self) -> dict[str, Any]:
        """The background scan or retrieval: id (one more for each started), kind, status (idle, running, done, cancelled,
        failed), progress (0..1, estimated from the time it should take), elapsed time, error."""
        t = self._task
        elapsed = 0.0
        if t["started"] is not None:
            elapsed = (t["finished"] or time.monotonic()) - t["started"]
        progress = 1.0 if t["status"] == "done" else (
            min(elapsed / t["expected_s"], 0.99) if t["status"] == "running" and t["expected_s"] else 0.0)
        return {"id": t["id"], "kind": t["kind"], "status": t["status"], "target_mm": t["target_mm"], "progress": round(progress, 3),
                "elapsed_s": round(elapsed, 3), "error": t["error"]}

    @read
    def spectrum(self, spectrometer: str = "linear") -> dict[str, list[float]]:
        """One spectrum from the linear or the SHG spectrometer, with its wavelengths (nm)."""
        spec = self._spectrometer(spectrometer)
        with self._idle():
            counts, status = spec.measure()
            if int(status) != 0:
                raise RuntimeError(f"{spectrometer} spectrum was not completed ({_status_name(status)})")
            return {"wavelength_nm": _plain(spec.wavelengths_nm), "counts": _plain(counts)}

    @read
    def scan_result(self, include_trace: bool = False) -> dict[str, Any] | None:
        """The last d-scan: positions (mm), the linear spectrum, the SHG wavelengths and the
        metadata; the SHG trace [position][pixel] too with ``include_trace``. None if none."""
        meas = self._meas
        if meas is None:
            return None
        out = {
            "positions_mm": _plain(meas.positions),
            "linear_wavelength_nm": _plain(meas.linear_wavelengths_nm) if self.has_linear else None,
            "linear_spectrum": _plain(meas.linear_spectrum) if self.has_linear else None,
            "shg_wavelength_nm": _plain(meas.shg_wavelengths_nm),
            "metadata": _metadata(meas.metadata),
        }
        if include_trace:
            out["trace"] = _plain(meas.shg_trace)
        return out

    @read
    def retrieval_result(self, include_traces: bool = False) -> dict[str, Any] | None:
        """The last retrieval: the pulse and its transform limit in time (fs), the retrieved
        spectrum and phase with the fitted phase, the phase fit (centre wavelength and
        coefficients in fs^n: GDD is the third), the reference position and the metadata
        (pulse width, transform limit, error, ...). With ``include_traces``, the measured
        and retrieved traces too. None if none."""
        ret = self._ret
        if ret is None:
            return None
        wl0, coefficients = ret.phase_fit_result
        reference = ret.reference_position_mm if ret.can_set_reference_position \
            else ret.metadata.max_shg_position_mm
        out = {
            "time_fs": _plain(ret.time),
            "pulse": _plain(ret.pulse_intensity),
            "tl_pulse": _plain(ret.tl_pulse_intensity),
            "linear_wavelength_nm": _plain(_maybe(lambda: ret.measurement.linear_wavelengths_nm)),
            "spectrum_intensity": _plain(ret.linear_spectrum_intensity),
            "spectrum_phase": _plain(ret.linear_spectrum_phase),
            "fitted_phase": _plain(ret.fitted_phase),
            "phase_fit": {"wavelength0_nm": _plain(wl0), "coefficients": _plain(list(coefficients))},
            "reference_position_mm": _plain(reference),
            "metadata": _metadata(ret.metadata),
        }
        if include_traces:
            out["measured_trace"] = _plain(ret.corrected_measured_shg_trace)
            out["retrieved_trace"] = _plain(ret.shg_trace)
        return out

    # -- compressor -----------------------------------------------------------------------

    def move_to(self, position_mm: float) -> None:
        """Move the wedges to ``position_mm`` (in the chosen unit), within the full range, and
        return when they are there. A long move at a low speed can take minutes: through a
        station, :meth:`start_move` does not keep the caller waiting."""
        self._check_move(position_mm)
        with self._idle():
            self._device.compressor.move_to(float(position_mm))
            self._cache["position_mm"] = self._position()

    def start_move(self, position_mm: float) -> dict[str, Any]:
        """Start moving the wedges to ``position_mm`` at the present speed, in the background;
        returns the task at once. Follow it with :meth:`task`. A move cannot be cancelled."""
        self._check_move(position_mm)
        with self._idle():
            distance = abs(float(position_mm) - self._cache["position_mm"])
            expected = distance / max(self._cache["speed_mm_s"], 1e-9) + 0.2

            def run() -> str:
                self._device.compressor.move_to(float(position_mm))
                self._cache["position_mm"] = self._position()
                return "done"

            self._start("move", expected, run, target_mm=float(position_mm))
        return self.task()

    def _check_move(self, position_mm: float) -> None:
        lo, hi = self._cache["full_range_mm"]
        if not lo <= float(position_mm) <= hi:
            raise ValueError(f"position {position_mm} mm is outside the compressor's range [{lo}, {hi}] mm")
        self._check_shutter()

    def _check_shutter(self) -> None:
        if self._cache.get("shutter") == "closed":
            raise RuntimeError("the shutter is closed (the stage is at the beam block): open_shutter() first")

    def set_speed(self, mm_s: float) -> None:
        """Compressor speed (mm/s), within the device's range."""
        lo, hi = self._cache["speed_range_mm_s"]
        if not lo <= float(mm_s) <= hi:
            raise ValueError(f"speed {mm_s} mm/s is outside [{lo}, {hi}] mm/s")
        with self._idle():
            self._device.compressor.speed_mm_s = float(mm_s)
            self._cache["speed_mm_s"] = self._speed()

    @limits(points=(2, 2048))
    def set_scan(self, min_mm: float, max_mm: float, points: int) -> None:
        """The d-scan's positions: from ``min_mm`` to ``max_mm`` (within the full range) in
        ``points`` steps."""
        lo, hi = self._cache["full_range_mm"]
        if not lo <= float(min_mm) < float(max_mm) <= hi:
            raise ValueError(f"the scan must go up within the compressor's range [{lo}, {hi}] mm")
        self._check_shutter()
        with self._idle():
            self._device.compressor.scan_position_range = ((float(min_mm), float(max_mm)), int(points))
            self._refresh_cache()

    @limits(spectrometer=_SPECTROMETERS)
    def set_integration(self, spectrometer: str, ms: float | None = None, averages: int | None = None) -> None:
        """Integration time (ms) and/or number of averages of one spectrometer, within its
        ranges. Changing them makes the device need a new dark."""
        spec = self._spectrometer(spectrometer)
        current = self._cache[spectrometer]
        if ms is not None:
            lo, hi = current["integration_range_ms"]
            if not lo <= float(ms) <= hi:
                raise ValueError(f"{spectrometer} integration {ms} ms is outside [{lo}, {hi}] ms")
        if averages is not None:
            lo, hi = current["averages_range"]
            if not lo <= int(averages) <= hi:
                raise ValueError(f"{spectrometer} averages {averages} is outside [{lo}, {hi}]")
        with self._idle():
            if ms is not None:
                spec.integration_time_ms = float(ms)
            if averages is not None:
                spec.num_averages = int(averages)
            self._refresh_cache()

    @limits(spectrometer=_SPECTROMETERS)
    def set_retrieval_range(self, spectrometer: str, min_nm: float, max_nm: float) -> None:
        """The wavelength range of one spectrometer used by retrievals (nm), within its full range."""
        spec = self._spectrometer(spectrometer)
        lo, hi = self._cache[spectrometer]["range_nm"]
        if not lo <= float(min_nm) < float(max_nm) <= hi:
            raise ValueError(f"the {spectrometer} range must go up within [{lo}, {hi}] nm")
        with self._idle():
            spec.retrieval_wavelength_range_nm = (float(min_nm), float(max_nm))
            self._refresh_cache()

    @limits(order=(0, 8), noise_threshold=(0.0, 1.0))
    def set_phase_fit(self, order: int, wavelength0_nm: float = 0.0, noise_threshold: float = 0.05) -> None:
        """The polynomial fit of new retrievals' phase: its order, centre wavelength (nm;
        0 for the spectrum's centre of mass) and the noise threshold (fraction of the peak)."""
        with self._idle():
            settings_type = type(self._device.phase_fit_settings)
            self._device.phase_fit_settings = settings_type(int(order), float(wavelength0_nm), float(noise_threshold))

    def open_shutter(self) -> None:
        """Open the shutter (the device must have one): the stage goes back to where it was."""
        with self._idle():
            self._need_shutter().open_shutter()
            self._refresh_cache()

    def close_shutter(self) -> None:
        """Close the shutter (the device must have one), blocking the beam: on a d-Micro the
        stage moves past its range to the beam block. Moves and scans are refused until
        :meth:`open_shutter`."""
        with self._idle():
            self._need_shutter().close_shutter()
            self._refresh_cache()

    def measure_dark(self) -> None:
        """Measure the dark of the spectrometers, replacing the previous one. With a shutter
        the device closes it for the dark and opens it again if it was open; without one,
        block the beam first."""
        with self._idle():
            self._device.measure_dark()
            self._refresh_cache()

    def clear_dark(self) -> None:
        """Forget the dark measurement."""
        with self._idle():
            self._device.clear_dark()
            self._refresh_cache()

    # -- scans and retrievals, in the background -------------------------------------------

    def start_scan(self) -> dict[str, Any]:
        """Start a d-scan over the scan range, in the background; returns the task at once.
        Follow it with :meth:`task`, stop it with :meth:`cancel`."""
        self._check_shutter()
        with self._idle():
            st = self._cache
            per_position = (st["shg"]["integration_ms"] * st["shg"]["averages"]) / 1000 + 0.02
            expected = st["scan"]["points"] * per_position + 1.0
            self._start("scan", expected, self._run_scan)
        return self.task()

    @limits(iterations=(1, 100_000))
    def start_retrieval(self, iterations: int = 500) -> dict[str, Any]:
        """Start a retrieval of the last scan with ``iterations`` iterations, in the
        background; returns the task at once."""
        if self._meas is None:
            raise RuntimeError("no scan to retrieve: start_scan() first")
        with self._idle():
            self._discard_retrieval = False
            self._start("retrieval", max(iterations * 0.005, 1.0), lambda: self._run_retrieval(int(iterations)))
        return self.task()

    def cancel(self) -> dict[str, Any]:
        """Cancel the running scan, or discard the running retrieval's result. A move
        cannot be stopped: it ends where it was going."""
        t = self._task
        if t["status"] == "running":
            if t["kind"] == "move":
                pass
            elif t["kind"] == "scan":
                try:
                    self._device.cancel_measurement()
                except Exception as e:  # the scan thread still ends and reports
                    self.log.warning("cancelling the scan: %s", e)
            else:
                self._discard_retrieval = True
        return self.task()

    def _start(self, kind: str, expected_s: float, work, target_mm: float | None = None) -> None:
        self._task = {"id": self._task["id"] + 1, "kind": kind, "status": "running", "target_mm": target_mm,
                      "started": time.monotonic(), "finished": None, "expected_s": float(expected_s), "error": None}
        self._thread = threading.Thread(target=self._background, args=(work,), daemon=True,
                                        name=f"{self.name}-{kind}")
        self._thread.start()

    def _background(self, work) -> None:
        status, error = "done", None
        try:
            with self._lock:
                status = work()
        except Exception as e:
            status, error = "failed", f"{type(e).__name__}: {e}"
            self.log.error("%s failed: %s", self._task["kind"], error)
        self._task.update(status=status, error=error, finished=time.monotonic())

    def _run_scan(self) -> str:
        meas, status = self._device.measure()
        if int(status) != 0:
            return "cancelled" if int(status) == 1 else "failed"
        self._meas, self._ret = meas, None
        return "done"

    def _run_retrieval(self, iterations: int) -> str:
        ret = self._meas.retrieve(iterations)
        if self._discard_retrieval:
            return "cancelled"
        self._ret = ret
        return "done"

    # -- safety and lifetime -------------------------------------------------------------

    def safe(self) -> None:
        """Stop any scan or retrieval and close the shutter, if there is one. The wedges stay
        where they are."""
        self.cancel()
        self._join(10.0)
        with self._lock:
            if self._device.compressor.has_shutter:
                self._device.compressor.close_shutter()
            self._refresh_cache()

    def close(self) -> None:
        if getattr(self, "_device", None) is None:
            return
        self.cancel()
        self._join(10.0)
        if self._owns_device:
            try:
                self._device.disconnect()
            except Exception as e:
                self.log.warning("disconnecting: %s", e)
        self._device = None

    def _join(self, timeout: float) -> None:
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    # -- helpers ---------------------------------------------------------------------------

    def _busy(self) -> bool:
        return self._task["status"] == "running"

    def _idle(self):
        """The device lock, refused while a background task runs (it holds the device)."""
        if self._busy():
            raise RuntimeError(f"a {self._task['kind']} is running: wait for it, or cancel() it")
        return self._lock

    def _cached_or_read(self, key: str, read_fn):
        if self._busy():
            return self._cache[key]
        with self._lock:
            value = read_fn()
        self._cache[key] = value
        return value

    def _set_unit(self, unit: str) -> None:
        current = self._device.compressor_unit
        enum = type(current)
        self._device.compressor_unit = enum(1 if unit == "insertion" else 0)

    def _spectrometer(self, which: str) -> Any:
        if which not in _SPECTROMETERS:
            raise ValueError('spectrometer must be "linear" or "shg"')
        if which == "linear" and not self.has_linear:
            raise RuntimeError("this d-scan has no linear spectrometer")
        return getattr(self._device, which)

    def _need_shutter(self) -> Any:
        compressor = self._device.compressor
        if not compressor.has_shutter:
            raise RuntimeError("this d-scan has no shutter")
        return compressor

    def _position(self) -> float:
        return round(float(self._device.compressor.position_mm), 4)

    def _speed(self) -> float:
        return float(self._device.compressor.speed_mm_s)

    def _spec_state(self, which: str) -> dict[str, Any]:
        spec = self._spectrometer(which)
        return {
            "integration_ms": float(spec.integration_time_ms),
            "averages": int(spec.num_averages),
            "integration_range_ms": [float(spec.min_integration_time_ms), float(spec.max_integration_time_ms)],
            "averages_range": [int(spec.min_num_averages), int(spec.max_num_averages)],
            "range_nm": _plain(list(spec.full_wavelength_range_nm)),
            "retrieval_range_nm": _plain(list(spec.retrieval_wavelength_range_nm)),
        }

    def _refresh_cache(self) -> None:
        with self._lock:
            d, c = self._device, self._device.compressor
            (lo, hi), points = c.scan_position_range
            self._cache = {
                "serial": str(d.serial_number), "product": str(d.product_name),
                "sim": bool(getattr(d, "simulated", False)),
                "connected": bool(d.is_connected), "calibrated": bool(d.is_calibrated),
                "unit": self.unit, "position_mm": self._position(),
                "full_range_mm": _plain(list(c.full_position_range_mm)),
                "speed_mm_s": self._speed(), "speed_range_mm_s": _plain(list(c.speed_range_mm_s)),
                "scan": {"min_mm": _plain(lo), "max_mm": _plain(hi), "points": int(points)},
                "shutter": ("closed" if c.shutter_is_closed else "open") if c.has_shutter else None,
                "needs_dark": bool(d.needs_dark), "has_dark": bool(d.has_measured_dark),
                "has_linear": self.has_linear,
                "linear": self._spec_state("linear") if self.has_linear else None,
                "shg": self._spec_state("shg"),
            }


def _has_linear(device: Any) -> bool:
    """Whether the device has a linear spectrometer: some d-scans have only the SHG one."""
    try:
        return int(device.linear.num_wavelengths) > 0
    except Exception:
        return False


def _maybe(read: Any) -> Any:
    try:
        return read()
    except Exception:
        return None


def _open_device(serial_number: str, unit: str) -> Any:
    """Connect to the real d-scan through Sphere's dscanpy."""
    try:
        import dscanpy
        from dscanpy.types import DScanCompressorPositionUnit
    except ImportError as e:
        raise ImportError(INSTALL) from e
    except OSError as e:  # dscanpy loads Sphere's library at import
        raise OSError(f"Sphere's d-scan library could not be loaded: {e}") from e
    serial = serial_number
    if not serial:
        found = dscanpy.DScan.get_devices_list()
        if not found:
            raise RuntimeError("no d-scan connected to this computer")
        serial = found[0]
    enum = DScanCompressorPositionUnit.MaterialInsertion if unit == "insertion" \
        else DScanCompressorPositionUnit.CompressorPosition
    device = dscanpy.DScan(serial, enum)
    device.connect()
    return device


def _status_name(status: Any) -> str:
    return getattr(status, "name", str(status)).lower()


def _metadata(meta: Any) -> dict[str, Any]:
    names = [n for n in dir(meta) if not n.startswith("_") and not callable(getattr(meta, n))]
    return {n: _plain(getattr(meta, n)) for n in names}


def _plain(value: Any) -> Any:
    """Plain JSON data: arrays to lists, numpy scalars to numbers, NaN to None, datetimes to ISO."""
    if isinstance(value, np.ndarray):
        return _plain(value.tolist())
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)) and not isinstance(value, bool):
        return int(value)
    if isinstance(value, (float, np.floating)):
        return None if not math.isfinite(float(value)) else float(value)
    return value
