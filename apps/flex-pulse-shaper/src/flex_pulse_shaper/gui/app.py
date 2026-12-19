"""Main window: tabs with a status strip in the tab-bar corner, a slim job bar, Status & Log tab."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime

import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStatusBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from flex.gui.widgets import FlexBadge, FlexLinkBadge

from . import theme
from .system import System, session_dir
from .widgets import LogPanel, StatusChip, StatusRow, muted

log = logging.getLogger("flex_pulse_shaper")
WARMUP_MIN = 30


def describe(system: System) -> dict:
    """(state, short text, long text) for spectrometer, SLM and calibration."""
    st = system.state
    out = {}
    # spectrometer
    err = st.get("spec_error", "")
    if st.get("spec"):
        i = st.get("spec_info", {})
        live = st.get("live")
        out["spec"] = ("error" if err else ("ok" if live else "busy"),
                       f"{i.get('exposure_ms', 0):g} ms · {'live' if live else 'paused'}",
                       f"{i.get('serial') or ''} · {i.get('wl_min', 0):.0f}–{i.get('wl_max', 0):.0f} nm · "
                       f"{i.get('exposure_ms', 0):g} ms · {'live' if live else 'paused'}" + (f"<br>{err}" if err else ""))
    else:
        out["spec"] = ("error" if err else "off", "off", "not connected" + (f"<br>{err}" if err else ""))
    # SLM
    err = st.get("slm_error", "")
    if st.get("slm"):
        ta, tb = st.get("temps", (np.nan, np.nan))
        mins = system.slm_minutes() or 0.0
        warming = mins < WARMUP_MIN
        modes = "/".join("HI" if st["high"][m] else "LO" for m in "AB")
        temp = f"{np.nanmean([ta, tb]):.1f} °C" if np.isfinite([ta, tb]).any() else "– °C"
        short = f"{temp} · {modes}" + (f" · warm-up {mins:.0f}/{WARMUP_MIN} min" if warming else "")
        out["slm"] = ("error" if err else ("busy" if warming else "ok"), short,
                      f"{st.get('slm_info', {}).get('guid', '')} · {modes} · A {ta:.1f} °C, B {tb:.1f} °C · "
                      f"{'warm-up ' if warming else 'on '}{mins:.0f} min" + (f"<br>{err}" if err else ""))
    else:
        out["slm"] = ("error" if err else "off", "off", "not connected" + (f"<br>{err}" if err else ""))
    # calibration
    cal, pm = system.cal, system.pixelmap
    if cal is None or pm is None:
        missing = [n for n, o in (("stripe map", pm), ("phase calibration", cal)) if o is None]
        out["cal"] = ("error", "missing", "missing: " + ", ".join(missing))
    else:
        meas = np.where(np.asarray(cal.meta.get("measured_a", np.zeros(1, bool))))[0]
        swl = pm.wavelength()
        cover = f"{swl[meas.max()]:.0f}–{swl[meas.min()]:.0f} nm" if meas.size else "?"
        state, dtxt = "ok", ""
        temps = cal.meta.get("temperature")
        now_t = np.asarray(st.get("temps", (np.nan, np.nan)), float)
        if temps is not None and st.get("slm") and np.isfinite(now_t).any():
            dT = float(np.nanmean(now_t) - np.mean(temps[-2:]))
            dtxt = f" · ΔT {dT:+.1f} °C"
            if abs(dT) > 1.0:
                state, dtxt = "busy", dtxt + " (recalibrate?)"
        name = system.cal_path.name if system.cal_path else "phase"
        out["cal"] = (state, cover + dtxt,
                      f"{name} · {cal.meta.get('date', '?')} · {cal.meta.get('mode', 'LO')} · {cover}{dtxt}"
                      + (" · <b>SIMULATED</b>" if cal.meta.get("sim") else ""))
    return out


class StatusStrip(QWidget):
    """Thin status chips shown in the tab bar's corner; clicking opens the Status & Log tab."""

    def __init__(self, system: System, on_click):
        super().__init__()
        self.sys = system
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 4, 2)
        lay.setSpacing(2)
        self.sim = QLabel(" SIMULATED ")
        self.sim.setStyleSheet(f"background:{theme.SIM}; color:white; font-weight:600; border-radius:3px; padding:1px 4px;")
        self.sim.setVisible(system.sim)
        lay.addWidget(self.sim)
        if system.server is not None:  # ours, served to FLEX
            self.flex = FlexLinkBadge(system.server)
        else:  # working through FLEX, or FLEX released the shaper to this window
            self.flex = FlexBadge("flex_pulse_shaper.instrument.PulseShaper",
                                  through_station=system.station_name is not None,
                                  station_name=system.station_name, simulated=system.sim,
                                  address=system.station_address)
        lay.addWidget(self.flex)
        self.chips = {k: StatusChip(n) for k, n in (("spec", "Spectrometer"), ("slm", "SLM"), ("cal", "Calibration"))}
        for c in self.chips.values():
            c.clicked.connect(on_click)
            lay.addWidget(c)

    def refresh(self) -> None:
        for key, (state, short, long) in describe(self.sys).items():
            self.chips[key].set(state, short, long.replace("<br>", "\n").replace("<b>", "").replace("</b>", ""))


class StatusTab(QWidget):
    """Instrument details + connect buttons, calibration, session info, and the full log."""

    def __init__(self, system: System, log_panel: LogPanel):
        super().__init__()
        self.sys = system
        self.spec_row = StatusRow("Spectrometer", "Connect")
        self.slm_row = StatusRow("SLM", "Connect")
        self.cal_row = StatusRow("Calibration")
        self.slm_init = QPushButton("Connect without init")
        self.slm_init.setToolTip("Attach to the SLM and keep the pattern currently on it.")
        inst = QGroupBox("Instruments")
        v = QVBoxLayout(inst)
        v.addWidget(self.spec_row)
        v.addWidget(self.slm_row)
        r = QHBoxLayout()
        r.addStretch(1)
        r.addWidget(self.slm_init)
        v.addLayout(r)
        v.addWidget(self.cal_row)
        v.addWidget(muted(f"Data and session log: {session_dir()}" + ("   ·   SIMULATED instruments" if system.sim else "")))

        logbox = QGroupBox("Log")
        lv = QVBoxLayout(logbox)
        lv.addWidget(log_panel)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(inst)
        lay.addWidget(logbox, 1)

        self.spec_row.button.clicked.connect(self._spec_clicked)
        self.slm_row.button.clicked.connect(self._slm_clicked)
        self.slm_init.clicked.connect(lambda: self.sys.connect_slm(initialize=False))

    def refresh(self) -> None:
        d = describe(self.sys)
        st = self.sys.state
        self.spec_row.set(d["spec"][0], d["spec"][2], "Disconnect" if st.get("spec") else "Connect")
        self.slm_row.set(d["slm"][0], d["slm"][2], "Disconnect" if st.get("slm") else "Connect")
        self.slm_init.setVisible(not st.get("slm"))
        self.cal_row.set(d["cal"][0], d["cal"][2])

    def _spec_clicked(self) -> None:
        if self.sys.state.get("spec"):
            self.sys.disconnect_spectrometer()
        else:
            self.sys.connect_spectrometer()

    def _slm_clicked(self) -> None:
        if self.sys.state.get("slm"):
            self.sys.disconnect_slm()
        else:
            self.sys.connect_slm(initialize=True)


class JobBar(QWidget):
    """Bottom status bar content: current job, slim progress bar, cancel."""

    def __init__(self, system: System):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 0, 6, 0)
        self.label = muted("Idle", wrap=False)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedWidth(220)
        self.cancel = QPushButton("Cancel")
        self.cancel.setFixedHeight(22)
        self.cancel.setStyleSheet("padding: 1px 10px; min-height: 0;")
        lay.addWidget(self.label, 1)
        lay.addWidget(self.bar)
        lay.addWidget(self.cancel)
        self.cancel.clicked.connect(system.cancel)
        system.busy.connect(self._busy)
        system.progress.connect(self._progress)
        self._names: list[str] = []
        self._busy("", False)

    def _busy(self, name: str, running: bool) -> None:
        if running:
            self._names.append(name)
        elif name in self._names:
            self._names.remove(name)
        active = bool(self._names)
        self.cancel.setVisible(active)
        self.bar.setVisible(active)
        self.label.setText(self._names[-1] if active else "Idle")
        self.bar.setRange(0, 0 if active else 1000)  # indeterminate until the first progress report
        self.bar.setValue(0)

    def _progress(self, name: str, frac: float, msg: str) -> None:
        self.bar.setRange(0, 1000)
        self.bar.setValue(int(frac * 1000))
        self.label.setText(f"{name}: {msg}" if msg else name)


class MainWindow(QMainWindow):
    def __init__(self, sim: bool, station: tuple | None = None, server=None):
        super().__init__()
        where = f" · FLEX station {station[0].name}" if station and server is None else ""
        self.setWindowTitle("Pulse shaper" + (" (simulated)" if sim else "") + where)
        self.resize(1500, 920)

        self.log_panel = LogPanel()
        log.addHandler(self.log_panel.handler)
        fh = logging.FileHandler(session_dir() / f"session_{datetime.now():%H%M%S}.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(fh)
        log.setLevel(logging.INFO)

        self.sys = System(sim=sim, station=station, server=server)

        from .tabs.spectrum import SpectrumTab
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.spectrum_tab = SpectrumTab(self.sys)
        self.tabs.addTab(self.spectrum_tab, "Spectrum")
        self._add_optional_tabs()
        self.status_tab = StatusTab(self.sys, self.log_panel)
        self.tabs.addTab(self.status_tab, "Status && Log")

        self.strip = StatusStrip(self.sys, lambda: self.tabs.setCurrentWidget(self.status_tab))
        self.tabs.setCornerWidget(self.strip, Qt.TopRightCorner)
        self.setCentralWidget(self.tabs)

        bar = QStatusBar()
        bar.setSizeGripEnabled(False)
        self.job_bar = JobBar(self.sys)
        bar.addWidget(self.job_bar, 1)
        self.setStatusBar(bar)
        if server is not None:  # a FLEX run holds the shaper: its commands win, ours wait
            self.strip.flex.held.connect(lambda who: bar.showMessage(
                f"{who} is using the shaper: changes from here wait until it ends" if who
                else "The FLEX run ended", 10000))

        self.sys.state_changed.connect(self.refresh_status)
        self.sys.calibration_changed.connect(self.refresh_status)
        self.refresh_status()

        quit_act = QAction("Quit", self)
        quit_act.setShortcut("Ctrl+Q")
        quit_act.triggered.connect(self.close)
        self.addAction(quit_act)

        log.info("Pulse shaper GUI started%s%s; data -> %s", " (SIMULATED instruments)" if sim else "",
                 f", serving to FLEX on port {server.port}" if server is not None
                 else f" through FLEX station '{station[0].name}'" if station else "", session_dir())
        QTimer.singleShot(100, self._autoconnect)
        self._clock = QTimer(self)
        self._clock.timeout.connect(self.refresh_status)  # warm-up minutes
        self._clock.start(30_000)

    def refresh_status(self, *_):
        self.strip.refresh()
        self.status_tab.refresh()

    def _add_optional_tabs(self) -> None:
        for modname, cls, title in (("slm", "SLMTab", "SLM"), ("calibration", "CalibrationTab", "Calibration"),
                                    ("shaping", "ShapingTab", "Shaping")):
            full = f"flex_pulse_shaper.gui.tabs.{modname}"
            try:
                mod = __import__(full, fromlist=[cls])
            except ModuleNotFoundError as e:
                if e.name != full:  # a real missing dependency, not a not-yet-written tab
                    raise
                continue
            tab = getattr(mod, cls)(self.sys)
            setattr(self, f"{modname}_tab", tab)
            self.tabs.addTab(tab, title)

    def _autoconnect(self) -> None:
        self.sys.connect_spectrometer()
        self.sys.connect_slm(initialize=True)

    def closeEvent(self, ev) -> None:
        reset = False
        if self.sys.state.get("slm"):
            box = QMessageBox(self)
            box.setWindowTitle("Quit")
            box.setText("Leave the current pattern on the SLM, or reset it (all stripes 0)?")
            leave = box.addButton("Leave pattern", QMessageBox.AcceptRole)
            reset_btn = box.addButton("Reset SLM", QMessageBox.DestructiveRole)
            cancel = box.addButton(QMessageBox.Cancel)
            box.setDefaultButton(leave)
            box.exec()
            if box.clickedButton() is cancel:
                ev.ignore()
                return
            reset = box.clickedButton() is reset_btn
        log.info("Shutting down%s", " (SLM reset)" if reset else "")
        self.sys.shutdown(reset_slm=reset)
        log.removeHandler(self.log_panel.handler)
        ev.accept()


def choose_mode(args) -> tuple[bool, tuple | None, object, str]:
    """(simulated, station, server, refusal).

    With ``--station``, or when this PC's FLEX opens the SLM and spectrometer itself
    (``driver = "pulse_shaper"``), the window works through that station. Otherwise the app
    serves its own shaper on ``--port`` for FLEX and works through that server (``--port 0``:
    the window opens the parts itself, not served)."""
    from flex.appkit import AppRunning

    if not args.sim:
        from ..station import find_station_shaper

        try:
            found = find_station_shaper(args.station)
        except Exception as e:  # a station that does not answer properly
            return False, None, None, f"Could not reach the FLEX station: {e}"
        if found is not None:
            station, name = found
            return bool(station.instruments[name].state()["sim"]), found, None, ""
        if args.station:
            return False, None, None, f"No pulse shaper on the FLEX station at {args.station}."
    if not args.port:
        return args.sim, None, None, ""
    from ..serving import NAME, serve

    try:
        _, server = serve(sim=args.sim, port=args.port)
    except AppRunning as e:
        return False, None, None, str(e)
    return args.sim, (server.connect("Pulse shaper window"), NAME), server, ""


def _parser() -> argparse.ArgumentParser:
    from ..serving import PORT

    ap = argparse.ArgumentParser(description="Pulse shaper: opens the SLM and spectrometer and serves the "
                                             "shaper to FLEX on its port; the window keeps working while FLEX runs")
    ap.add_argument("--sim", action="store_true", help="simulated instruments")
    ap.add_argument("--headless", action="store_true", help="no window: serve the shaper until Ctrl+C")
    ap.add_argument("--port", type=int, default=PORT, help=f"port served to FLEX (default {PORT}; 0: none)")
    ap.add_argument("--station", default="", help="a FLEX station on another PC, e.g. tcp://pc:29500")
    return ap


def headless(args) -> int:
    """The shaper without a window: both parts opened, served to FLEX until Ctrl+C."""
    import time

    from flex.appkit import AppRunning

    from ..serving import serve

    try:
        shaper, server = serve(sim=args.sim, port=args.port or None)
    except AppRunning as e:
        print(e, file=sys.stderr)
        return 1
    for what, connect in (("spectrometer", shaper.connect_spectrometer), ("SLM", shaper.connect_slm)):
        try:
            connect()
        except Exception as e:  # the other part can still be used
            print(f"{what}: {e}", file=sys.stderr)
    print(f"Pulse shaper{' (simulated)' if args.sim else ''} serving on {server.address}. Ctrl+C to stop.",
          flush=True)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.close()
        shaper.close()
    return 0


def main(argv=None) -> None:
    args = _parser().parse_args(argv)
    if args.headless:
        sys.exit(headless(args))
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("Pulse shaper")
    theme.apply(app)
    sim, station, server, refusal = choose_mode(args)
    if refusal:
        QMessageBox.critical(None, "Pulse shaper", refusal)
        sys.exit(1)
    win = MainWindow(sim=sim, station=station, server=server)
    win.show()
    code = app.exec()
    if server is not None:  # stop serving, then close the parts the window left open
        shaper = server.station.instruments.get("shaper")
        server.close()
        if shaper is not None:
            shaper.close()
    sys.exit(code)
