"""The d-scan app: main window, status strip, and how it finds its d-scan.

It works on a d-scan instrument (:class:`~flex_drivers.sphere.dscan.DScan`) and
only through its operations, so the same window runs on:

* the station's d-scan, when FLEX runs one (the app must not open the device then);
* its own, opened here, when FLEX does not;
* the simulation, with ``--sim``.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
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

from flex.gui import theme
from flex.gui.widgets import FlexBadge, LogPanel, StatusChip, StatusRow, badge, muted

from .. import paths
from .compressor import CompressorTab
from .live import LiveTab
from .scan import ScanTab
from .session import Session

log = logging.getLogger("flex_dscan")
DRIVER = "flex_drivers.sphere.dscan.DScan"
CLIENT = "d-scan app"


def describe(session: Session) -> dict[str, tuple[str, str, str]]:
    """Status of each part: (state, short text, longer text)."""
    st = session.state
    if not st:
        return {"device": ("off", "connecting", ""), "wedges": ("off", "–", ""), "task": ("off", "idle", "")}
    device = ("ok" if st.get("connected") else "error",
              f"{st.get('product') or 'd-scan'} {st.get('serial') or ''}".strip(),
              ("calibrated" if st.get("calibrated") else "not calibrated")
              + (" · dark needed" if st.get("needs_dark") else ""))
    if st.get("needs_dark"):
        device = ("busy", device[1] + " · dark needed", device[2])
    pos = st.get("position_mm")
    wedges = ("ok", "–" if pos is None else f"{pos:.3f} mm", f"unit: {st.get('unit')}")
    task = st.get("task") or {}
    if task.get("status") == "running":
        state = ("busy", f"{task['kind']} {100 * (task.get('progress') or 0):.0f} %", "")
    elif task.get("status") == "failed":
        state = ("error", f"{task['kind']} failed", task.get("error") or "")
    else:
        state = ("ok", task.get("status") if task.get("kind") else "idle", "")
    return {"device": device, "wedges": wedges, "task": state}


class StatusStrip(QWidget):
    def __init__(self, session: Session, on_click):
        super().__init__()
        self.session = session
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 4, 2)
        lay.setSpacing(2)
        if session.sim:
            lay.addWidget(badge("SIMULATED", theme.SIM))
        # working through FLEX, or FLEX released the d-scan to this window
        self.flex = FlexBadge(DRIVER, through_station=session.station_name is not None,
                              station_name=session.station_name, simulated=session.sim,
                              address=session.station_address)
        lay.addWidget(self.flex)
        self.chips = {k: StatusChip(n) for k, n in (("device", "d-scan"), ("wedges", "Wedges"), ("task", "Task"))}
        for chip in self.chips.values():
            chip.clicked.connect(on_click)
            lay.addWidget(chip)

    def refresh(self) -> None:
        for key, (state, short, long) in describe(self.session).items():
            self.chips[key].set(state, short, long)


class StatusTab(QWidget):
    def __init__(self, session: Session, log_panel: LogPanel):
        super().__init__()
        self.session = session
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        self.rows = {k: StatusRow(t) for k, t in (("device", "d-scan"), ("wedges", "Wedges"), ("task", "Task"))}
        for row in self.rows.values():
            lay.addWidget(row)
        where = (f"FLEX station {session.station_name}" if session.station_name
                 else "this app (FLEX is not running the d-scan)")
        lay.addWidget(muted(f"The d-scan is held by {where}. Saved data and the session log: {paths.session_dir()}"))
        lay.addWidget(log_panel, 1)

    def refresh(self) -> None:
        for key, (state, short, long) in describe(self.session).items():
            self.rows[key].set(state, f"{short}   {long}".strip())


class JobBar(QWidget):
    def __init__(self, session: Session):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 0, 4, 0)
        self.label = QLabel("")
        self.label.setProperty("muted", True)
        self.bar = QProgressBar()
        self.bar.setMaximumWidth(260)
        self.bar.setTextVisible(False)
        self.cancel = QPushButton("Cancel")
        self.cancel.clicked.connect(session.cancel)
        lay.addWidget(self.label, 1)
        lay.addWidget(self.bar)
        lay.addWidget(self.cancel)
        self._idle()
        session.busy.connect(lambda name, running: self._busy(name) if running else self._idle())
        session.progress.connect(self._progress)

    def _busy(self, name: str) -> None:
        self.label.setText(name)
        self.bar.setRange(0, 0)
        self.bar.show()
        self.cancel.show()

    def _idle(self) -> None:
        self.label.setText("")
        self.bar.hide()
        self.cancel.hide()

    def _progress(self, name: str, fraction: float, message: str) -> None:
        self.bar.show()
        self.bar.setRange(0, 1000)
        self.bar.setValue(int(fraction * 1000))
        self.label.setText(message or name)


class MainWindow(QMainWindow):
    def __init__(self, dscan, *, sim: bool, station=None):
        super().__init__()
        where = f" · FLEX station {station.name}" if station is not None else ""
        self.setWindowTitle("d-scan" + (" (simulated)" if sim else "") + where)
        self.resize(1500, 920)

        self.log_panel = LogPanel()
        log.addHandler(self.log_panel.handler)
        self._file_log = logging.FileHandler(paths.session_dir() / f"session_{datetime.now():%H%M%S}.log",
                                             encoding="utf-8")
        self._file_log.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(self._file_log)
        log.setLevel(logging.INFO)
        logging.getLogger("flex.gui").addHandler(self.log_panel.handler)

        self.session = Session(dscan, sim=sim, station=station)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(LiveTab(self.session), "Live")
        self.tabs.addTab(CompressorTab(self.session), "Compressor")
        self.tabs.addTab(ScanTab(self.session), "d-scan")
        self.status_tab = StatusTab(self.session, self.log_panel)
        self.tabs.addTab(self.status_tab, "Status && Log")
        self.strip = StatusStrip(self.session, lambda: self.tabs.setCurrentWidget(self.status_tab))
        self.tabs.setCornerWidget(self.strip, Qt.TopRightCorner)
        self.setCentralWidget(self.tabs)
        bar = QStatusBar()
        bar.setSizeGripEnabled(False)
        bar.addWidget(JobBar(self.session), 1)
        self.setStatusBar(bar)

        self.session.state_changed.connect(lambda _: self._refresh())
        self._refresh()
        log.info("d-scan app started%s%s; data -> %s", " (SIMULATED)" if sim else "",
                 f" through FLEX station '{station.name}'" if station is not None else "", paths.session_dir())
        self._clock = QTimer(self)
        self._clock.timeout.connect(self._refresh)
        self._clock.start(2000)

    def _refresh(self) -> None:
        self.strip.refresh()
        self.status_tab.refresh()

    def closeEvent(self, ev) -> None:
        task = (self.session.state.get("task") or {})
        if task.get("status") == "running" and self.session.station is None:
            answer = QMessageBox.question(self, "Quit", f"A {task['kind']} is running. Cancel it and quit?")
            if answer != QMessageBox.Yes:
                ev.ignore()
                return
        self.session.shutdown()
        log.removeHandler(self.log_panel.handler)
        log.removeHandler(self._file_log)
        self._file_log.close()
        ev.accept()


def open_dscan(args) -> tuple:
    """(dscan, sim, station): the station's d-scan when FLEX runs one, else the app's own."""
    from flex.appkit import open_instrument
    from flex_drivers.sphere.dscan import DScan

    unit = getattr(args, "unit", "stage")
    if args.sim:
        return DScan.simulated("dscan", unit=unit), True, None
    dscan, station = open_instrument(DRIVER, local=lambda: DScan("dscan", args.serial, unit=unit),
                                     address=args.station,
                                     client=CLIENT, standalone=args.standalone)
    sim = bool(dscan.state().get("sim")) if station is not None else False
    return dscan, sim, station


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="d-scan: works through FLEX when FLEX runs the d-scan, "
                                             "otherwise opens the device itself")
    ap.add_argument("--sim", action="store_true", help="the simulation, on its own")
    ap.add_argument("--standalone", action="store_true", help="open the device directly, never through FLEX")
    ap.add_argument("--station", default="", help="a FLEX station on another PC, e.g. tcp://pc:29500")
    ap.add_argument("--serial", default="", help="the d-scan's serial number (default: the first found)")
    ap.add_argument("--unit", choices=("stage", "insertion"), default="stage",
                    help="positions in mm of stage travel (default) or of glass inserted; "
                         "through FLEX, the station's setting applies")
    args = ap.parse_args(argv)
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("d-scan")
    theme.apply(app)
    try:
        dscan, sim, station = open_dscan(args)
    except Exception as e:
        QMessageBox.critical(None, "d-scan", f"{e}\n\nStart with --sim to use the simulation.")
        sys.exit(1)
    win = MainWindow(dscan, sim=sim, station=station)
    win.show()
    sys.exit(app.exec())
