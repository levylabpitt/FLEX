"""Shared state + the hardware thread.

All instrument access happens on one worker thread (:class:`HardwareThread`): jobs are
queued and run one at a time; while idle it acquires live spectra and polls the SLM.
The GUI talks only to :class:`System` (main thread), which mirrors the instrument state
and re-emits everything as Qt signals.

The hardware thread always works on a shaper instrument, through a
:class:`~flex_pulse_shaper.rig.Rig`. On its own it makes its own
:class:`~flex_pulse_shaper.instrument.PulseShaper` and attaches the SLM and the
spectrometer (or the simulator's) as they connect. When FLEX runs this pulse
shaper, it uses the station's instead: the same operations, under the station's
rules. Nothing above this module knows which one it has.
"""

from __future__ import annotations

import itertools
import logging
import queue
import time
import traceback
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import QObject, QThread, QTimer, Signal

from .. import paths
from ..dualmask import PixelMap, StripeCalibration
from ..hardware import connect_slm, connect_spectrometer
from ..rig import Cancelled, Context, Rig

log = logging.getLogger("flex_pulse_shaper")

DISPLAY_HZ = 20  # max rate at which live spectra are pushed to the plots
session_dir = paths.session_dir


class Job:
    _ids = itertools.count(1)

    def __init__(self, name: str, fn: Callable, on_done=None, on_error=None, quiet=False):
        self.id = next(self._ids)
        self.name, self.fn = name, fn
        self.on_done, self.on_error = on_done, on_error
        self.quiet = quiet  # internal/fast jobs: no busy indicator


class HardwareThread(QThread):
    spectrum = Signal(object, object, float)  # wl, counts, timestamp
    job_started = Signal(int, str, bool)  # id, name, quiet
    job_progress = Signal(str, float, str)  # name, fraction, message
    job_data = Signal(str, object)  # name, payload
    job_finished = Signal(int, object, str)  # id, result, error ("" if ok)
    state = Signal(dict)

    def __init__(self, sim: bool, station: tuple | None = None, server: Any = None):
        super().__init__()
        self.sim = sim
        #: (RemoteStation, shaper name) when the shaper is reached through a server: FLEX's
        #: station, or this app's own (``server``), which opens the parts itself
        self.station = station
        self.own = server is not None
        self.world = None
        if station is not None:  # the station's shaper
            remote, name = station
            self.shaper = remote.instruments[name]
        else:  # our own; its parts are connected below, one at a time
            from ..instrument import PulseShaper

            self.shaper = PulseShaper("shaper", sim=sim)
        #: the app's view of the shaper: the same in both cases
        self.rig = Rig(self.shaper)
        self._q: queue.Queue[Job] = queue.Queue()
        self._stop = False
        self._cancel = False
        self.live = True
        self.live_avg = 1
        self._last_poll = 0.0
        self._temps = (float("nan"), float("nan"))
        self._error = {"spec": "", "slm": ""}

    # called from the GUI thread
    def submit(self, job: Job) -> None:
        self._q.put(job)

    def cancel(self) -> None:
        self._cancel = True

    def stop(self) -> None:
        self._stop = True

    # -- thread body ---------------------------------------------------------------

    def run(self) -> None:
        while not self._stop:
            live = self.live and self.rig.has_spectrometer
            try:
                job = self._q.get(timeout=0.0 if live else 0.05)
            except queue.Empty:
                job = None
            if job is not None:
                self._run_job(job)
                continue
            if live:
                try:
                    s = self.rig.spectrum(self.live_avg)
                    self.spectrum.emit(self.rig.wavelength, s, time.time())
                except Exception as e:  # keep the loop alive; report once
                    self._fail("spec", e)
                    time.sleep(0.5)
            self._poll()

    def _run_job(self, job: Job) -> None:
        self._cancel = False
        self.job_started.emit(job.id, job.name, job.quiet)
        ctx = Context(on_progress=lambda f, m: self.job_progress.emit(job.name, f, m),
                      on_data=lambda n, p: self.job_data.emit(n, p),
                      is_cancelled=lambda: self._cancel or self._stop)
        try:
            result = job.fn(self, ctx)
            err = ""
        except Cancelled:
            result, err = None, "cancelled"
        except Exception as e:
            result, err = None, f"{type(e).__name__}: {e}"
            log.debug(traceback.format_exc())
        self.job_finished.emit(job.id, result, err)
        self._sync()

    def _poll(self) -> None:
        """Every few seconds: temperatures, and the levels anyone else (a run) has set."""
        if time.monotonic() - self._last_poll < 5:
            return
        self._last_poll = time.monotonic()
        self._sync()

    def _sync(self) -> None:
        try:
            st = self.rig.sync()
            if st["temperatures"]:
                self._temps = tuple(st["temperatures"])
        except Exception as e:
            self._fail("slm", e)
        self.emit_state()

    def _fail(self, which: str, e: Exception) -> None:
        msg = f"{type(e).__name__}: {e}"
        if self._error[which] != msg:
            self._error[which] = msg
            log.error("%s: %s", "Spectrometer" if which == "spec" else "SLM", msg)
            self.emit_state()

    def emit_state(self) -> None:
        r, shaper = self.rig, self.rig.state(fresh=False)
        st = {
            "sim": self.sim,
            "spec": r.has_spectrometer,
            "slm": r.has_slm,
            "spec_error": self._error["spec"],
            "slm_error": self._error["slm"],
            "levels_a": r.levels_a.copy(),
            "levels_b": r.levels_b.copy(),
            "high": dict(r.high),
            "temps": self._temps,
            "live": self.live,
            "station": self.station[1] if self.station and not self.own else None,
        }
        if r.has_spectrometer:
            lo, hi = shaper["wavelength_range"]
            st.update(spec_info=dict(serial=shaper["serial"], wl_min=lo, wl_max=hi,
                                     exposure_ms=shaper["exposure_ms"]))
        if r.has_slm:
            st.update(slm_info=dict(guid=shaper["guid"]))
        self.state.emit(st)

    # -- connecting the parts (run on this thread) -----------------------------------
    # On our own we open the hardware and attach it to our shaper. Through this app's own
    # server the served shaper opens them (ServedShaper). Through FLEX's station there is
    # nothing to open: the station holds both parts, and nothing is reset.

    def _world(self):
        if self.world is None:
            from ..sim import SimWorld
            self.world = SimWorld()
        return self.world

    def connect_spec(self, exposure_ms: float) -> dict:
        try:
            if self.station is None:
                spec = connect_spectrometer(self._world() if self.sim else None, exposure_ms)
                self.shaper.attach(spectrometer=spec)
                self.rig.refresh()
            elif self.own:
                self.shaper.connect_spectrometer(exposure_ms)
                self.rig.refresh()
            self._error["spec"] = ""
            return {"serial": self.rig.state()["serial"]}
        except Exception as e:
            self._error["spec"] = f"{type(e).__name__}: {e}"
            raise

    def disconnect_spec(self) -> None:
        if self.own:
            self.shaper.disconnect_spectrometer()
            self.rig.refresh()
            return
        if self.station is not None:
            return
        spec = self.shaper.components.get("spectrometer")
        self.shaper.attach(spectrometer=None)
        self.rig.refresh()
        if spec is not None:
            spec.close()

    def connect_slm(self, initialize: bool) -> dict:
        try:
            if self.station is None:
                slm = connect_slm(self._world() if self.sim else None, initialize=initialize)
                self.shaper.attach(slm=slm, initialize=initialize)
                self.rig.refresh()
            elif self.own:
                self.shaper.connect_slm(initialize)
                self.rig.refresh()
            self._error["slm"] = ""
            self._last_poll = 0
            st = self.rig.state()
            return {**(st["version"] or {}), "guid": st["guid"]}
        except Exception as e:
            self._error["slm"] = f"{type(e).__name__}: {e}"
            raise

    def disconnect_slm(self) -> None:
        if self.own:
            self.shaper.disconnect_slm()
            self.rig.refresh()
            return
        if self.station is not None:
            return
        slm = self.shaper.components.get("slm")
        self.shaper.attach(slm=None)
        self.rig.refresh()
        if slm is not None:
            slm.close()


class System(QObject):
    """Main-thread facade: state mirror, calibration, reference/dark, job submission."""

    spectrum = Signal(object, object)  # wl, counts
    state_changed = Signal(dict)
    calibration_changed = Signal()
    reference_changed = Signal()
    busy = Signal(str, bool)  # job name, running
    progress = Signal(str, float, str)
    job_data = Signal(str, object)

    def __init__(self, sim: bool = False, station: tuple | None = None, server: Any = None):
        """``station``: (RemoteStation, shaper name) to work through a server: FLEX's
        station, or this app's own ``server`` (:class:`flex.appkit.AppServer`), which serves
        the shaper to FLEX. ``sim`` says whether the shaper is simulated."""
        super().__init__()
        self.sim = sim
        self.server = server
        through_flex = station is not None and server is None
        self.station_name = station[0].name if through_flex else None
        self.station_address = station[0].address if through_flex else ""
        self.hw = HardwareThread(sim, station, server)
        self.state: dict = {"spec": False, "slm": False, "sim": sim}
        self.wl: np.ndarray | None = None
        self.last: np.ndarray | None = None
        self.last_time = 0.0
        self.reference: np.ndarray | None = None
        self.dark: np.ndarray | None = None
        self.pixelmap: PixelMap | None = None
        self.cal: StripeCalibration | None = None
        self.cal_path: Path | None = None
        self.pixelmap_path: Path | None = None
        self._callbacks: dict[int, Job] = {}
        self._running: set[int] = set()
        self.slm_since: datetime | None = None

        self.hw.spectrum.connect(self._on_spectrum)
        self._fresh = False
        self._display = QTimer(self)
        self._display.timeout.connect(self._emit_latest)
        self._display.start(int(1000 / DISPLAY_HZ))
        self.hw.state.connect(self._on_state)
        self.hw.job_started.connect(self._on_started)
        self.hw.job_finished.connect(self._on_finished)
        self.hw.job_progress.connect(self.progress)
        self.hw.job_data.connect(self.job_data)
        self.hw.start()
        self.load_default_calibration()

    # -- jobs --------------------------------------------------------------------------

    def run(self, name: str, fn: Callable, on_done=None, on_error=None, quiet=False) -> int:
        """Queue ``fn(hw, ctx)`` on the hardware thread; callbacks run on the GUI thread."""
        job = Job(name, fn, on_done, on_error, quiet)
        self._callbacks[job.id] = job
        self.hw.submit(job)
        return job.id

    def cancel(self) -> None:
        self.hw.cancel()

    def _on_started(self, jid: int, name: str, quiet: bool) -> None:
        if not quiet:
            self._running.add(jid)
            self.busy.emit(name, True)

    def _on_finished(self, jid: int, result, err: str) -> None:
        job = self._callbacks.pop(jid, None)
        if jid in self._running:
            self._running.discard(jid)
            self.busy.emit(job.name if job else "", False)
        if job is None:
            return
        if err:
            if err == "cancelled":
                log.warning("%s cancelled", job.name)
            else:
                log.error("%s failed: %s", job.name, err)
            if job.on_error:
                job.on_error(err)
        elif job.on_done:
            job.on_done(result)

    # -- instrument control --------------------------------------------------------------

    def connect_spectrometer(self, exposure_ms: float = 1.5) -> None:
        self.run("Connect spectrometer", lambda hw, ctx: hw.connect_spec(exposure_ms),
                 on_done=lambda info: log.info("Spectrometer connected%s",
                                               f" ({info['serial']})" if info.get("serial") else ""))

    def disconnect_spectrometer(self) -> None:
        self.run("Disconnect spectrometer", lambda hw, ctx: hw.disconnect_spec(),
                 on_done=lambda _: log.info("Spectrometer disconnected"))

    def connect_slm(self, initialize: bool = True) -> None:
        self.run("Connect SLM", lambda hw, ctx: hw.connect_slm(initialize),
                 on_done=lambda info: log.info("SLM connected: %s, firmware %s.%s%s", info.get("guid"),
                                               info.get("major"), info.get("minor"),
                                               "" if initialize else " (not initialised)"))

    def disconnect_slm(self) -> None:
        self.run("Disconnect SLM", lambda hw, ctx: hw.disconnect_slm(),
                 on_done=lambda _: log.info("SLM disconnected"))

    def set_live(self, on: bool) -> None:
        self.hw.live = on
        self.hw.emit_state()

    def set_live_avg(self, n: int) -> None:
        self.hw.live_avg = max(1, int(n))

    def set_exposure(self, ms: float) -> None:
        def fn(hw, ctx):
            hw.rig.exposure_ms = ms
        self.run("Set exposure", fn, quiet=True)

    # -- calibration ----------------------------------------------------------------------

    def load_default_calibration(self) -> None:
        # the simulator starts from the shipped calibration and never touches the lab's folder
        folder = paths.defaults_dir() if self.sim else paths.calibration_dir()
        pm, cal = folder / paths.PIXELMAP, folder / paths.phase_file("LO")
        if pm.exists():
            self.set_pixelmap(PixelMap.load(pm), pm)
        if cal.exists():
            self.set_calibration(StripeCalibration.load(cal), cal)

    def set_pixelmap(self, pm: PixelMap, path: Path | None = None) -> None:
        self.pixelmap, self.pixelmap_path = pm, path
        self.run("Set pixel map", lambda hw, ctx: hw.rig.set_pixelmap(pm, path), quiet=True)
        self.calibration_changed.emit()

    def set_calibration(self, cal: StripeCalibration, path: Path | None = None) -> None:
        self.cal, self.cal_path = cal, path
        self.run("Set calibration", lambda hw, ctx: hw.rig.set_calibration(cal, path), quiet=True)
        self.calibration_changed.emit()

    # -- reference / dark ------------------------------------------------------------------

    def capture(self, kind: str, avg: int = 10) -> None:
        def done(s):
            if kind == "reference":
                self.reference = s
                self.reference_changed.emit()
            else:
                self.dark = s
                self.run("Set background", lambda hw, ctx: setattr(hw.rig, "dark", s), quiet=True)
            log.info("Captured %s (%d averages)", kind, avg)
        self.run(f"Capture {kind}", lambda hw, ctx: hw.rig.spectrum(avg, settle=True), on_done=done)

    def clear_dark(self) -> None:
        self.dark = None
        self.run("Clear background", lambda hw, ctx: setattr(hw.rig, "dark", None), quiet=True)

    # -- signal handlers ------------------------------------------------------------------

    def _on_spectrum(self, wl, s, t) -> None:
        # only store: the display timer emits the newest spectrum at <= DISPLAY_HZ, so a slow
        # redraw drops stale frames instead of building up a growing backlog
        self.wl, self.last, self.last_time = wl, s, t
        self._fresh = True

    def _emit_latest(self) -> None:
        if self._fresh:
            self._fresh = False
            self.spectrum.emit(self.wl, self.last)

    def _on_state(self, st: dict) -> None:
        if st.get("slm") and self.slm_since is None:
            self.slm_since = datetime.now()
        elif not st.get("slm"):
            self.slm_since = None
        self.state = st
        self.state_changed.emit(st)

    def slm_minutes(self) -> float | None:
        """Minutes since the SLM was connected in this session (warm-up indicator)."""
        return None if self.slm_since is None else (datetime.now() - self.slm_since).total_seconds() / 60

    def shutdown(self, reset_slm: bool) -> None:
        def fn(hw, ctx):
            if hw.rig.has_slm and reset_slm:
                hw.rig.init_slm()
            hw.disconnect_slm()
            hw.disconnect_spec()
        self.hw.live = False
        self.run("Shutdown", fn)
        deadline = time.monotonic() + 10
        while self._callbacks and time.monotonic() < deadline:
            from PySide6.QtWidgets import QApplication
            QApplication.processEvents()
            time.sleep(0.02)
        self.hw.stop()
        self.hw.wait(3000)
