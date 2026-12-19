"""PiezoScanner as a FLEX instrument: ``driver = "piezoscanner"`` in flex.toml.

The instrument owns the DSA cards through the same :class:`~flex_piezoscanner.core.Engine`
as the desktop app, so scans, sweeps and moves are identical, hardware-timed
programs whichever of the two runs them. Only one of them holds the hardware at
a time (see :mod:`flex_piezoscanner.core.lock`): while FLEX holds it the window
offers to release it from FLEX, and gives it back when it closes.

Everything is in **volts at the amplifier input**, as in the app's files and
presets. :meth:`PiezoScanner.info` gives each axis' safe window and calibration
(``position = offset + scale * volts``); :meth:`PiezoScanner.to_volts` converts.

Moves are quick (slew-limited to ``motion.max_slew``, 200 V/s by default) and
:meth:`PiezoScanner.move` returns when the stage is there. Scans, sweeps,
locate and optimize take seconds to hours: ``start_*`` returns at once,
:meth:`PiezoScanner.task` reports progress and the result, :meth:`PiezoScanner.stop`
ends them. That keeps a station's queue free, so an abort and the safe state
still work. :mod:`flex_piezoscanner.procedures` has blocking versions for run
scripts.

Every scan is saved as the app saves it (HDF5, same layout, opens in the app),
under ``<FLEX data root>/piezoscanner/<date>/``.
"""

from __future__ import annotations

import os
import queue
import threading
import time
from concurrent.futures import Future
from datetime import datetime
from typing import Any

import numpy as np

from flex.instrument import Instrument, read
from flex.instrument.rules import local

from .core import load_config, load_position, open_rig
from .core.config import AppConfig
from .core.engine import (
    Aborted, Engine, ErrorEvent, InfoEvent, LineEvent, PositionEvent, ProgressEvent, SliceEvent,
    SweepEvent,
)
from .core.plans import PLANES, SCAN_MODES, ScanSpec, SweepSpec, check_scan, raster_seconds
from .core.storage import scan_file_for

LOCATE_MODES = ("peak", "dip", "rise", "fall", "level")
_BUSY_WAIT = 10.0  # s: how long safe() waits for a running operation to stop


class _Done:
    """Queued behind an operation's last event, so its results are complete when handled."""

    def __init__(self, task_id: int, future: Future):
        self.task_id, self.future = task_id, future


def _nan_to_none(values: np.ndarray) -> list:
    out = np.asarray(values, dtype=float).tolist()
    if np.isnan(values).any():
        def clean(v):
            return [clean(x) for x in v] if isinstance(v, list) else (None if v != v else v)
        out = clean(out)
    return out


def _ident(text: str) -> str:
    s = "".join(c.lower() if c.isalnum() else "_" for c in text).strip("_")
    return s or "input"


class PiezoScanner(Instrument):
    """Piezo XYZ stage on NI DSA cards: raster scans, Z stacks, sweeps, locate and optimize."""

    def __init__(self, name: str = "piezo", *, config: str = "", simulate: bool = False,
                 data_dir: str = "", realtime: bool = True, app_config: AppConfig | None = None,
                 engine: Engine | None = None, **kwargs: Any):
        """``config``: the app's config.yaml (the app's own file by default, so FLEX uses
        the wiring set in the app's Settings → Hardware). ``simulate``: the built-in
        simulator instead of the cards. ``data_dir``: where scans are saved (default
        ``<FLEX data root>/piezoscanner``). ``realtime``: pace the simulator to real
        time (tests turn it off). ``engine``: a running engine to serve instead of opening
        the cards (the app's window shares its own this way); it stays the caller's."""
        super().__init__(name, **kwargs)
        if app_config is None:
            app_config, problem = load_config(config or None)
            if problem:
                self.log.warning(problem)
        if simulate:
            app_config.daq.simulate = True
        self.config = app_config
        self.simulate = bool(app_config.daq.simulate)
        self._data_dir = data_dir
        self._owns_engine = engine is None
        if engine is not None:
            self.engine = engine
            self.simulate = bool(engine.rig.simulated)
        else:
            rig, _ = open_rig(app_config, owner=f"FLEX instrument '{name}'", fallback=False, realtime=realtime)
            try:
                self.engine = Engine(rig, app_config, load_position(), remember=not self.simulate)
            except Exception:
                rig.close()
                lock = getattr(rig, "lock", None)
                if lock is not None:
                    lock.release()
                raise
        self._events = self.engine.listen()
        self._address = "daqmx://" + ",".join(app_config.daq.devices) + (" (simulated)" if self.simulate else "")
        self._lock = threading.Lock()  # guards the task and scan records below
        self._task: dict[str, Any] = {"id": 0, "kind": None, "status": "idle", "started": None,
                                      "finished": None, "progress": 0.0, "error": None, "result": None,
                                      "path": None, "expected_s": None}
        self._scan: dict[str, Any] | None = None  # the current or last scan: spec, stack, lines, file
        self._sweeps: list[dict[str, Any]] = []   # sweeps of the current task (locate shows two)
        self._position = dict(self.engine.position)
        self._messages: list[str] = []
        self._closed = False

        for axis in self.engine.axes:
            setattr(self, axis, self.add_parameter(
                axis, getter=lambda a=axis: self._position[a], setter=lambda v, a=axis: self.move(**{a: v}),
                unit="V", doc=f"{axis.upper()} output (V). Setting it moves the stage there."))
        self._input_params: dict[str, int] = {}
        for k, inp in enumerate(self.engine.inputs):
            pname = f"ai_{_ident(inp.name)}"
            if pname not in self.parameters:
                self._input_params[pname] = k
                param = self.add_parameter(pname, getter=lambda k=k: self._mean(k), unit="V",
                                           doc=f"Input '{inp.name}' ({inp.channel}): mean over 50 ms.")
                if not hasattr(type(self), pname):
                    setattr(self, pname, param)

        self._drainer = threading.Thread(target=self._drain, name=f"piezo-{name}-events", daemon=True)
        self._drainer.start()
        if self._owns_engine:
            self.engine.start()

    @classmethod
    def simulated(cls, name: str = "piezo", **options: Any) -> PiezoScanner:
        """The app's simulator: the same cards' timing and delays, a stage with a little
        lag, and a sample with a pattern and a focal plane 40 µm up in Z."""
        options.pop("simulate", None)
        return cls(name, simulate=True, **options)

    # -- reading -------------------------------------------------------------

    @read
    def info(self) -> dict[str, Any]:
        """Axes with their safe windows (V) and calibration, inputs, sample rate, scan modes,
        whether it is the simulator, and the DAQ report."""
        cfg = self.config
        axes = {}
        for a in self.engine.axes:
            p = cfg.profile(a)
            lo, hi = self.engine.limits[a]
            axes[a] = {"min_v": lo, "max_v": hi, "unit": p.unit, "scale": p.scale, "offset": p.offset,
                       "calibrated": p.calibrated, "profile": p.name, "channel": cfg.axes[a].channel}
        return {"axes": axes,
                "inputs": [{"index": k, "name": i.name, "channel": i.channel, "range_v": i.range,
                            "coupling": i.coupling, "parameter": next(
                                (n for n, j in self._input_params.items() if j == k), None)}
                           for k, i in enumerate(self.engine.inputs)],
                "sample_rate": self.engine.fs, "max_slew_v_per_s": cfg.motion.max_slew,
                "planes": list(PLANES), "scan_modes": list(SCAN_MODES), "locate_modes": list(LOCATE_MODES),
                "simulated": self.simulate, "daq": list(self.engine.rig.info) + list(self.engine.report)}

    @read
    def position(self) -> dict[str, float]:
        """Every output's commanded voltage (V)."""
        return dict(self._position)

    @read
    def state(self) -> dict[str, Any]:
        """``idle``, ``moving``, ``scanning``, ``sweeping``, ``optimizing``, ``line``,
        ``generating`` or ``fault``; the position; the task."""
        return {"state": self.engine.state, "busy": self.engine.busy, "position": dict(self._position),
                "task": self.task()}

    @read
    def task(self) -> dict[str, Any]:
        """The background operation (scan, sweep, locate, optimize): id (one more for each
        started), kind, status (idle, running, done, stopped, failed), progress 0..1,
        elapsed and expected seconds, the saved file, the result, the error."""
        with self._lock:
            t = dict(self._task)
        elapsed = 0.0
        if t["started"] is not None:
            elapsed = (t["finished"] or time.time()) - t["started"]
        t["elapsed_s"] = round(elapsed, 3)
        return t

    @read
    def read_inputs(self, seconds: float = 0.05) -> dict[str, dict[str, float]]:
        """Mean and standard deviation of every input over the last ``seconds`` (V)."""
        data = self._recent(seconds)[: self.engine.n_inputs]
        return {i.name: {"mean": float(data[k].mean()) if data.shape[1] else float("nan"),
                         "std": float(data[k].std()) if data.shape[1] else float("nan")}
                for k, i in enumerate(self.engine.inputs)}

    @read
    def scope(self, seconds: float = 0.5, points: int = 1000) -> dict[str, Any]:
        """The last ``seconds`` of every input and commanded output, reduced to at most
        ``points`` per channel (mean of each bin): ``channels``, ``dt`` (s between points),
        ``data`` (one list per channel). For a quick look; the full rate stays in the instrument."""
        data = self._recent(seconds)
        points = max(int(points), 2)
        n = data.shape[1]
        step = max(1, int(np.ceil(n / points)))
        m = n // step
        reduced = data[:, n - m * step:].reshape(data.shape[0], m, step).mean(axis=2) if m else data[:, :0]
        return {"channels": list(self.engine.channel_names), "dt": step / self.engine.fs,
                "data": reduced.astype(float).tolist()}

    @read
    def lines(self, since: int = 0, limit: int = 64) -> dict[str, Any]:
        """Image lines of the current or last scan, in the order they were measured, from
        number ``since`` on (at most ``limit``): each with its slice, row, slow-axis value (V)
        and pixels (one list per input). ``next`` is the ``since`` for the next call."""
        with self._lock:
            s = self._scan
            if s is None:
                return {"scan": None, "next": 0, "lines": []}
            order = s["order"][since: since + max(int(limit), 1)]
            out = [{"slice": sl, "row": row, "slow_v": slow, "pixels": s["stack"][:, sl, row, :].tolist()}
                   for sl, row, slow in order]
            return {"scan": s["id"], "next": since + len(out), "total": s["total"], "lines": out}

    @read
    def image(self, channel: int | str = 0, slice: int = 0) -> dict[str, Any]:
        """One channel of the current or last scan as rows (row 0 at the low end of the slow
        axis; None where not measured yet), with the fast and slow ranges (V)."""
        k = self._channel(channel)
        with self._lock:
            s = self._scan
            if s is None:
                raise RuntimeError("No scan yet")
            img = s["stack"][k, slice]
            spec: ScanSpec = s["spec"]
            return {"scan": s["id"], "channel": self.engine.inputs[k].name, "slice": slice,
                    "fast": spec.fast, "slow": spec.slow, "fast_range_v": list(spec.fast_range),
                    "slow_range_v": list(spec.slow_range), "angle": spec.angle,
                    "stack_value_v": spec.stack_values[slice] if spec.is_stack else None,
                    "rows": _nan_to_none(img), "path": s["path"]}

    @read
    def sweeps(self) -> list[dict[str, Any]]:
        """The sweeps of the last sweep, locate or optimize: axis, values (V), data (one list
        per input), the feature found (V) and a label."""
        with self._lock:
            return [dict(s) for s in self._sweeps]

    @read
    def to_volts(self, axis: str, position: float) -> float:
        """The output voltage for a position on ``axis`` in its calibrated unit."""
        return self.config.profile(self._axis(axis)).to_volts(position)

    @read
    def to_position(self, axis: str, volts: float) -> float:
        """The calibrated position on ``axis`` for an output voltage."""
        return self.config.profile(self._axis(axis)).to_unit(volts)

    @read
    def estimate(self, plane: str = "XY", center: list[float] | None = None, size: list[float] | None = None,
                 pixels: int | list[int] = 128, line_time: float = 0.05, mode: str = "raster",
                 angle: float = 0.0, down: bool = False, settle: float = 0.002, overscan: float = 0.05,
                 lag: float = 0.0, dwell: float | None = None, stack: dict | None = None) -> dict[str, Any]:
        """Check a scan without running it: whether it fits the safe windows (``ok``, and
        ``problem`` if not), its estimated duration (s) and its pixel size. Same arguments
        as :meth:`start_scan`."""
        try:
            spec = self._spec(plane, center, size, pixels, line_time, mode, angle, down, settle,
                              overscan, lag, dwell, stack)
        except ValueError as e:
            return {"ok": False, "problem": str(e)}
        seconds = raster_seconds(spec, self._position, fs=self.engine.fs,
                                 max_slew=self.config.motion.max_slew, limits=self.engine.limits,
                                 z_settle=self.config.motion.z_settle)
        if seconds != seconds:
            return {"ok": False, "problem": check_scan(spec, self._position, fs=self.engine.fs,
                                                       max_slew=self.config.motion.max_slew,
                                                       limits=self.engine.limits,
                                                       z_settle=self.config.motion.z_settle)}
        return {"ok": True, "seconds": round(seconds, 2), "spec": _spec_dict(spec),
                "pixel_v": [(spec.fast_range[1] - spec.fast_range[0]) / spec.n_fast,
                            (spec.slow_range[1] - spec.slow_range[0]) / spec.n_slow]}

    # -- changing ------------------------------------------------------------

    def move(self, x: float | None = None, y: float | None = None, z: float | None = None,
             aux: float | None = None, approach: bool = False) -> dict[str, float]:
        """Move the outputs given (V) along a smooth, slew-limited path and return the
        position when they are there. A target outside an axis' safe window is refused. ``approach``: arrive from below, which cancels the
        piezo's hysteresis (for going back to a feature found by a sweep)."""
        targets = {a: float(v) for a, v in (("x", x), ("y", y), ("z", z), ("aux", aux)) if v is not None}
        for a, v in targets.items():
            lo, hi = self.engine.limits[self._axis(a)]
            if not lo - 1e-9 <= v <= hi + 1e-9:  # refused, not clipped: the caller must know
                raise ValueError(f"{a.upper()} = {v:g} V is outside the safe window {lo:g} to {hi:g} V")
        if not targets:
            return dict(self._position)
        self._idle_or_raise("move")
        future = self.engine.approach(**targets) if approach else self.engine.move(**targets)
        position = self._result(future)
        self._position.update(position)  # now, not when the event thread catches up
        return dict(self._position)

    def start_scan(self, plane: str = "XY", center: list[float] | None = None,
                   size: list[float] | None = None, pixels: int | list[int] = 128,
                   line_time: float = 0.05, mode: str = "raster", angle: float = 0.0,
                   down: bool = False, settle: float = 0.002, overscan: float = 0.05, lag: float = 0.0,
                   dwell: float | None = None, stack: dict | None = None, save: bool = True,
                   name: str = "") -> dict[str, Any]:
        """Start a 2D scan, or a Z stack, and return at once (follow it with :meth:`task`).

        ``plane``: XY, XZ or YZ (fast axis first). ``center``, ``size``: the region in V on
        (fast, slow); by default the current position and a quarter of the travel.
        ``pixels``: n, or [n_fast, n_slow]. ``line_time``: s per line, the acquired ramp only
        (raster and meander). ``mode``: raster (acquire forward, robust), meander (both ways,
        about 2x faster, needs ``lag`` tuned) or step (move, settle and integrate per pixel;
        give ``dwell`` in s per pixel). ``angle``: rotation of the fast axis (deg, XY only).
        ``down``: from the top of the region. ``stack``: {"from": V, "to": V, "slices": n} on
        Z (XY only). ``save``: write the HDF5 file (``name`` is added to its file name)."""
        spec = self._spec(plane, center, size, pixels, line_time, mode, angle, down, settle, overscan,
                          lag, dwell, stack)
        self._idle_or_raise("scan")
        problem = check_scan(spec, self._position, fs=self.engine.fs, max_slew=self.config.motion.max_slew,
                             limits=self.engine.limits, z_settle=self.config.motion.z_settle)
        if problem:
            raise ValueError(problem)
        seconds = raster_seconds(spec, self._position, fs=self.engine.fs,
                                 max_slew=self.config.motion.max_slew, limits=self.engine.limits,
                                 z_settle=self.config.motion.z_settle)
        names = [i.name for i in self.engine.inputs]
        stack_arr = np.full((len(names), spec.n_slices, spec.n_slow, spec.n_fast), np.nan, dtype=np.float32)
        sfile = path = None
        if save:
            path = self._scan_path(name)
            sfile = scan_file_for(path, spec, self.engine, extra={"flex_instrument": self.name})
        with self._lock:
            task_id = self._begin("scan", expected=seconds if seconds == seconds else None, path=path)
            self._scan = {"id": task_id, "spec": spec, "stack": stack_arr, "order": [], "file": sfile,
                          "path": path, "saved": set(), "last_slice": 0,
                          "total": spec.n_slices * spec.n_slow}
        self._follow(task_id, self.engine.scan(spec))
        return self.task()

    def start_sweep(self, axis: str, start: float, stop: float, points: int = 400,
                    duration: float = 2.0) -> dict[str, Any]:
        """Sweep one axis from ``start`` to ``stop`` (V) in ``duration`` s, reading every input
        at ``points`` positions; the data is in :meth:`sweeps` when it is done."""
        spec = SweepSpec(self._axis(axis), float(start), float(stop), int(points), float(duration))
        self._idle_or_raise("sweep")
        with self._lock:
            task_id = self._begin("sweep", expected=duration + 0.3)
        self._follow(task_id, self.engine.sweep(spec))
        return self.task()

    def start_locate(self, axis: str, start: float, stop: float, channel: int | str = 0,
                     mode: str = "peak", level: float | None = None, refine: bool = True,
                     points: int = 400, duration: float = 2.0) -> dict[str, Any]:
        """Sweep ``axis`` and find a feature of one input: ``peak``, ``dip``, steepest ``rise``
        or ``fall`` (a surface edge), or a ``level`` crossing. ``refine`` adds a fine sweep
        over ±10 % around it. The result is the feature's position (V), or None; the stage is
        not moved there (``move(..., approach=True)`` does that)."""
        if mode not in LOCATE_MODES:
            raise ValueError(f"mode must be one of {', '.join(LOCATE_MODES)}")
        spec = SweepSpec(self._axis(axis), float(start), float(stop), int(points), float(duration))
        k = self._channel(channel)
        self._idle_or_raise("locate")
        with self._lock:
            task_id = self._begin("locate", expected=(duration + 0.3) * (2 if refine else 1))
        self._follow(task_id, self.engine.locate(spec, k, mode, level, refine))
        return self.task()

    def start_optimize(self, channel: int | str = 0, ranges: dict[str, float] | None = None,
                       mode: str = "peak", iterations: int = 3, duration: float = 0.3,
                       level: float | None = None) -> dict[str, Any]:
        """Maximise (``peak``) or minimise (``dip``) one input by sweeping each axis in
        ``ranges`` ({axis: ± half range in V}) in turn, halving the ranges each iteration
        and parking on the optimum every time. The result is the final position and value."""
        if mode not in LOCATE_MODES:
            raise ValueError(f"mode must be one of {', '.join(LOCATE_MODES)}")
        ranges = {self._axis(a): float(r) for a, r in (ranges or {}).items()}
        k = self._channel(channel)
        self._idle_or_raise("optimize")
        with self._lock:
            task_id = self._begin("optimize", expected=iterations * len(ranges) * (duration + 0.5))
        self._follow(task_id, self.engine.optimize(k, ranges, mode, int(iterations), float(duration), level))
        return self.task()

    def stop(self) -> dict[str, Any]:
        """Stop the running scan, sweep, locate or optimize. The stage stays where it was
        stopped (its position is read back from the outputs); a scan keeps its file."""
        self.engine.stop()
        return self.task()

    def safe(self) -> None:
        """Stop whatever is running and hold the outputs where they are. The stage is not
        moved: a move could crash an objective or a tip into the sample. Add a ``move`` to
        ``[instruments.<name>.safe]`` in flex.toml if this setup should park somewhere."""
        self.engine.stop()
        end = time.monotonic() + _BUSY_WAIT
        while self.engine.busy and time.monotonic() < end:
            time.sleep(0.02)
        if self.engine.busy:
            raise RuntimeError(f"still {self.engine.state} after {_BUSY_WAIT:g} s")

    @local
    def close(self) -> None:
        """Stop, close the cards and free the hardware for the app (or FLEX, later)."""
        if self._closed:
            return
        self._closed = True
        if self._owns_engine:
            self.engine.stop()
            self.engine.shutdown()
        self.engine.unlisten(self._events)
        self._events.put(None)
        self._drainer.join(timeout=2)
        with self._lock:
            self._close_file(False)

    # -- internals -----------------------------------------------------------

    def _axis(self, axis: str) -> str:
        a = str(axis).lower()
        if a not in self.engine.limits:
            raise ValueError(f"No axis '{axis}' (configured: {', '.join(self.engine.axes)})")
        return a

    def _channel(self, channel: int | str) -> int:
        names = [i.name for i in self.engine.inputs]
        if isinstance(channel, str) and not channel.lstrip("-").isdigit():
            for k, n in enumerate(names):
                if n == channel or f"ai_{_ident(n)}" == channel:
                    return k
            raise ValueError(f"No input '{channel}' (inputs: {', '.join(names)})")
        k = int(channel)
        if not 0 <= k < len(names):
            raise ValueError(f"Input index {k} out of range (0 to {len(names) - 1})")
        return k

    def _idle_or_raise(self, what: str) -> None:
        if self.engine.busy:
            raise RuntimeError(f"Cannot {what}: the scanner is {self.engine.state}. Stop it first.")

    def _spec(self, plane, center, size, pixels, line_time, mode, angle, down, settle, overscan,
              lag, dwell, stack) -> ScanSpec:
        plane = str(plane).upper()
        if plane not in PLANES:
            raise ValueError(f"plane must be one of {', '.join(PLANES)}")
        fast, slow = PLANES[plane]
        for a in (fast, slow):
            self._axis(a)
        if mode not in SCAN_MODES:
            raise ValueError(f"mode must be one of {', '.join(SCAN_MODES)}")
        (lf, hf), (ls, hs) = self.engine.limits[fast], self.engine.limits[slow]
        cf, cs = (center if center is not None else (self._position[fast], self._position[slow]))
        wf, ws = (size if size is not None else ((hf - lf) / 4, (hs - ls) / 4))
        nf, ns = (pixels, pixels) if isinstance(pixels, (int, float)) else pixels
        nf, ns = int(nf), int(ns)
        if nf < 2 or ns < 1:
            raise ValueError("pixels must be at least 2 along the fast axis and 1 along the slow axis")
        if mode == "step" and dwell is not None:
            line_time = float(dwell) * nf
        if angle and plane != "XY":
            raise ValueError("angle applies to XY scans only")
        stack_axis, stack_values = None, ()
        if stack:
            if plane != "XY" or "z" not in self.engine.limits:
                raise ValueError("a stack needs an XY scan and a Z axis")
            stack_axis = "z"
            stack_values = tuple(float(v) for v in np.linspace(float(stack["from"]), float(stack["to"]),
                                                                int(stack["slices"])))
        scales = (self.config.profile(fast).scale, self.config.profile(slow).scale)
        return ScanSpec(fast=fast, slow=slow, fast_range=(cf - wf / 2, cf + wf / 2),
                        slow_range=(cs - ws / 2, cs + ws / 2), n_fast=nf, n_slow=ns,
                        line_time=float(line_time), settle=float(settle), overscan=float(overscan),
                        slow_down=bool(down), lag=float(lag), stack_axis=stack_axis,
                        stack_values=stack_values, angle=float(angle), scales=scales, mode=mode)

    def _scan_path(self, name: str) -> str:
        folder = self._data_dir
        if not folder:
            from .paths import root

            folder = str(root())
        folder = os.path.join(folder, datetime.now().strftime("%Y%m%d"))
        os.makedirs(folder, exist_ok=True)
        tag = "".join(c if c.isalnum() or c in "-_" else "_" for c in name).strip("_")
        return os.path.join(folder, datetime.now().strftime("Scan_%Y%m%d_%H%M%S") + (f"_{tag}" if tag else "") + ".h5")

    def _begin(self, kind: str, *, expected: float | None = None, path: str | None = None) -> int:
        task_id = self._task["id"] + 1
        self._task = {"id": task_id, "kind": kind, "status": "running", "started": time.time(),
                      "finished": None, "progress": 0.0, "error": None, "result": None, "path": path,
                      "expected_s": round(expected, 2) if expected else None}
        self._sweeps = []
        return task_id

    def _follow(self, task_id: int, future: Future) -> None:
        future.add_done_callback(lambda f: self._events.put(_Done(task_id, f)))

    def _result(self, future: Future, timeout: float = 60.0) -> Any:
        try:
            return future.result(timeout)
        except Aborted:
            raise RuntimeError("Stopped") from None

    def _recent(self, seconds: float) -> np.ndarray:
        n = int(max(float(seconds), 1.0 / self.engine.fs) * self.engine.fs)
        data, _ = self.engine.ring.latest(n)
        return data

    def _mean(self, k: int) -> float:
        data = self._recent(0.05)
        return float(data[k].mean()) if data.shape[1] else float("nan")

    def _drain(self) -> None:
        """Keep the instrument's view of the engine current: position, scan lines and files,
        sweeps, the end of each task."""
        q: queue.Queue = self._events
        while True:
            e = q.get()
            if e is None:
                return
            try:
                self._handle(e)
            except Exception as exc:  # noqa: BLE001 - never let the drain die
                self.log.error("Event %s failed: %s", type(e).__name__, exc)

    def _handle(self, e: object) -> None:
        if isinstance(e, PositionEvent):
            self._position.update(e.position)
        elif isinstance(e, _Done):
            self._finish(e)
        elif self._task["status"] != "running":
            return  # the window's own work: its scans, sweeps and progress are not this task's
        elif isinstance(e, LineEvent):
            with self._lock:
                s = self._scan
                if s is not None:
                    s["stack"][:, e.slice, e.row, :] = e.pixels
                    s["order"].append((e.slice, e.row, e.slow_value))
                    s["last_slice"] = e.slice
        elif isinstance(e, SliceEvent):
            with self._lock:
                s = self._scan
                if s is not None and e.done and s["file"] is not None:
                    s["file"].write_slice(e.slice, s["stack"][:, e.slice])
                    s["saved"].add(e.slice)
        elif isinstance(e, ProgressEvent):
            with self._lock:
                self._task["progress"] = round(float(e.fraction), 4)
        elif isinstance(e, SweepEvent):
            with self._lock:
                self._sweeps.append({"axis": e.axis, "values": np.asarray(e.axis_values).tolist(),
                                     "data": np.asarray(e.data).tolist(), "target": e.target, "label": e.tag})
        elif isinstance(e, ErrorEvent):
            self.log.error("%s", e.message)
        elif isinstance(e, InfoEvent):
            self.log.info("%s", e.message)

    def _finish(self, done: _Done) -> None:
        f = done.future
        with self._lock:
            if self._task["id"] != done.task_id:
                return
            t = self._task
            t["finished"] = time.time()
            try:
                result = f.result()
            except Aborted:
                t["status"], result = "stopped", None
            except Exception as exc:  # noqa: BLE001 - reported through task()
                t["status"], t["error"], result = "failed", str(exc), None
            else:
                t["status"] = "done"
            if t["kind"] == "scan":
                completed = bool(result is not None and result.completed)
                if result is not None:
                    t["result"] = {"completed": completed, "lines": result.lines, "slices": result.slices}
                    if not completed and t["status"] == "done":
                        t["status"] = "stopped"
                self._close_file(completed)
                if completed:
                    t["progress"] = 1.0
            elif t["kind"] == "sweep" and result is not None:
                t["result"] = {"points": len(result[0])}
                t["progress"] = 1.0
            elif t["kind"] in ("locate", "optimize"):
                t["result"] = result
                if t["status"] == "done":
                    t["progress"] = 1.0

    def _close_file(self, completed: bool) -> None:
        s = self._scan
        if s is None or s["file"] is None:
            return
        f, s["file"] = s["file"], None
        if s["order"] and s["last_slice"] not in s["saved"]:
            f.write_slice(s["last_slice"], s["stack"][:, s["last_slice"]])
        f.close(completed)


def _spec_dict(spec: ScanSpec) -> dict[str, Any]:
    from dataclasses import asdict

    return {k: (list(v) if isinstance(v, tuple) else v) for k, v in asdict(spec).items()}


__all__ = ["PiezoScanner"]
