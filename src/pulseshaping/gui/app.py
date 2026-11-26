"""Main window: status header, tabs, log panel."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QColor, QTextCharFormat
from PySide6.QtWidgets import (QApplication, QDockWidget, QGroupBox, QHBoxLayout, QLabel, QMainWindow,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QTabWidget,
                               QVBoxLayout, QWidget)

from .system import System, session_dir
from .widgets import QtLogHandler, StatusRow

log = logging.getLogger("pulseshaping")
WARMUP_MIN = 30


class Header(QWidget):
    def __init__(self, system: System):
        super().__init__()
        self.sys = system
        self.spec_row = StatusRow("Spectrometer", "Connect")
        self.slm_row = StatusRow("SLM", "Connect")
        self.cal_row = StatusRow("Calibration")
        rows = QVBoxLayout()
        rows.setSpacing(4)
        for r in (self.spec_row, self.slm_row, self.cal_row):
            rows.addWidget(r)

        self.sim_badge = QLabel(" SIMULATED ")
        self.sim_badge.setStyleSheet("background:#7b3fb3; color:white; font-weight:bold; border-radius:3px;")
        self.sim_badge.setVisible(system.sim)
        self.job_label = QLabel("Idle")
        self.job_label.setMinimumWidth(260)
        self.job_bar = QProgressBar()
        self.job_bar.setRange(0, 1000)
        self.job_bar.setTextVisible(False)
        self.job_bar.setFixedWidth(260)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setEnabled(False)
        job = QVBoxLayout()
        top = QHBoxLayout()
        top.addWidget(self.sim_badge)
        top.addStretch(1)
        top.addWidget(self.cancel_btn)
        job.addLayout(top)
        job.addWidget(self.job_label)
        job.addWidget(self.job_bar)

        box = QGroupBox()
        lay = QHBoxLayout(box)
        lay.addLayout(rows, 1)
        lay.addSpacing(20)
        lay.addLayout(job)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 0)
        outer.addWidget(box)

        self.spec_row.button.clicked.connect(self._spec_clicked)
        self.slm_row.button.clicked.connect(self._slm_clicked)
        self.cancel_btn.clicked.connect(system.cancel)
        system.state_changed.connect(self.refresh)
        system.calibration_changed.connect(self.refresh)
        system.busy.connect(self._busy)
        system.progress.connect(self._progress)
        self._slm_since: datetime | None = None
        self._busy_names: list[str] = []
        self.refresh()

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

    def _busy(self, name: str, running: bool) -> None:
        if running:
            self._busy_names.append(name)
        elif name in self._busy_names:
            self._busy_names.remove(name)
        active = bool(self._busy_names)
        self.cancel_btn.setEnabled(active)
        self.job_label.setText(self._busy_names[-1] if active else "Idle")
        if not active:
            self.job_bar.setRange(0, 1000)
            self.job_bar.setValue(0)
        else:
            self.job_bar.setRange(0, 0)  # busy until the first progress report

    def _progress(self, name: str, frac: float, msg: str) -> None:
        self.job_bar.setRange(0, 1000)
        self.job_bar.setValue(int(frac * 1000))
        self.job_label.setText(f"{name}: {msg}" if msg else name)

    def refresh(self, *_):
        st = self.sys.state
        # spectrometer
        if st.get("spec"):
            i = st.get("spec_info", {})
            err = st.get("spec_error")
            text = (f"{i.get('serial') or ''}  ·  {i.get('wl_min', 0):.0f}–{i.get('wl_max', 0):.0f} nm  ·  "
                    f"{i.get('exposure_ms', 0):g} ms  ·  {'live' if st.get('live') else 'paused'}")
            self.spec_row.set("error" if err else ("ok" if st.get("live") else "busy"),
                              text + (f"  ·  {err}" if err else ""), "Disconnect")
        else:
            err = st.get("spec_error")
            self.spec_row.set("error" if err else "off", "not connected" + (f"  ·  {err}" if err else ""), "Connect")
        # SLM
        if st.get("slm"):
            if self._slm_since is None:
                self._slm_since = datetime.now()
            ta, tb = st.get("temps", (np.nan, np.nan))
            mins = (datetime.now() - self._slm_since).total_seconds() / 60
            warm = f"warm-up {mins:.0f}/{WARMUP_MIN} min" if mins < WARMUP_MIN else f"on {mins:.0f} min"
            modes = "/".join("HI" if st["high"][m] else "LO" for m in "AB")
            text = (f"{st.get('slm_info', {}).get('guid', '')}  ·  {modes}  ·  "
                    f"A {ta:.1f} °C  B {tb:.1f} °C  ·  {warm}")
            err = st.get("slm_error")
            self.slm_row.set("error" if err else ("busy" if mins < WARMUP_MIN else "ok"),
                             text + (f"  ·  {err}" if err else ""), "Disconnect")
        else:
            self._slm_since = None
            err = st.get("slm_error")
            self.slm_row.set("error" if err else "off", "not connected" + (f"  ·  {err}" if err else ""), "Connect")
        # calibration
        cal, pm = self.sys.cal, self.sys.pixelmap
        if cal is None or pm is None:
            missing = [n for n, o in (("pixel map", pm), ("phase calibration", cal)) if o is None]
            self.cal_row.set("error", "missing: " + ", ".join(missing))
        else:
            meas = np.where(cal.meta.get("measured_a", np.zeros(1, bool)))[0]
            swl = pm.wavelength()
            cover = f"{swl[meas.max()]:.0f}–{swl[meas.min()]:.0f} nm" if meas.size else "?"
            temps = cal.meta.get("temperature")
            text = f"{self.sys.cal_path.name if self.sys.cal_path else 'phase'}  ·  {cal.meta.get('date', '?')}  ·  {cover}"
            state = "ok"
            now_t = np.asarray(st.get("temps", (np.nan, np.nan)), float)
            if temps is not None and st.get("slm") and np.isfinite(now_t).any():
                dT = np.nanmean(now_t) - np.mean(temps[-2:])
                text += f"  ·  ΔT {dT:+.1f} °C"
                if abs(dT) > 1.0:
                    state = "busy"
                    text += " (recalibrate?)"
            self.cal_row.set(state, text)


class LogPanel(QPlainTextEdit):
    COLORS = {logging.WARNING: "#b36b00", logging.ERROR: "#c62828"}

    def __init__(self):
        super().__init__()
        self.setReadOnly(True)
        self.setMaximumBlockCount(5000)
        self.handler = QtLogHandler()
        self.handler.record.connect(self.append_record)

    def append_record(self, text: str, level: int) -> None:
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(self.COLORS.get(level, "#202020")))
        cur = self.textCursor()
        cur.movePosition(cur.MoveOperation.End)
        cur.insertText(text + "\n", fmt)
        self.setTextCursor(cur)
        self.ensureCursorVisible()


class MainWindow(QMainWindow):
    def __init__(self, sim: bool):
        super().__init__()
        self.setWindowTitle("Pulse shaper" + (" (simulated)" if sim else ""))
        self.resize(1500, 950)

        self.log_panel = LogPanel()
        log.addHandler(self.log_panel.handler)
        fh = logging.FileHandler(session_dir() / f"session_{datetime.now():%H%M%S}.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(fh)
        log.setLevel(logging.INFO)

        self.sys = System(sim=sim)
        self.header = Header(self.sys)

        from .tabs.spectrum import SpectrumTab
        self.tabs = QTabWidget()
        self.spectrum_tab = SpectrumTab(self.sys)
        self.tabs.addTab(self.spectrum_tab, "Spectrum")
        self._add_optional_tabs()

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.header)
        lay.addWidget(self.tabs, 1)
        self.setCentralWidget(central)

        dock = QDockWidget("Log", self)
        dock.setWidget(self.log_panel)
        dock.setFeatures(QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetFloatable)
        self.addDockWidget(Qt.BottomDockWidgetArea, dock)
        self.resizeDocks([dock], [140], Qt.Vertical)

        quit_act = QAction("Quit", self)
        quit_act.setShortcut("Ctrl+Q")
        quit_act.triggered.connect(self.close)
        self.addAction(quit_act)

        log.info("Pulse shaper GUI started%s; data -> %s", " (SIMULATED instruments)" if sim else "", session_dir())
        QTimer.singleShot(100, self._autoconnect)
        self._clock = QTimer(self)
        self._clock.timeout.connect(self.header.refresh)  # warm-up minutes
        self._clock.start(30_000)

    def _add_optional_tabs(self) -> None:
        for modname, cls, title in (("slm", "SLMTab", "SLM"), ("calibration", "CalibrationTab", "Calibration"),
                                    ("shaping", "ShapingTab", "Shaping")):
            full = f"pulseshaping.gui.tabs.{modname}"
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


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Pulse shaper GUI")
    ap.add_argument("--sim", action="store_true", help="use simulated instruments")
    args = ap.parse_args(argv)
    pg.setConfigOptions(antialias=True, background="w", foreground="k")
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Pulse shaper")
    app.setStyle("Fusion")
    win = MainWindow(sim=args.sim)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
