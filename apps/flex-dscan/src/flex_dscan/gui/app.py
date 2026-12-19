"""The d-scan app: main window, status strip, and how it finds its d-scan.

It works on a d-scan instrument (:class:`~flex_drivers.sphere.dscan.DScan`) and
only through its operations, so the same window runs on:

* its own, opened here and served to FLEX on port 29522 (FLEX lists it as
  ``driver = "flex.remote"``, ``address = "tcp://localhost:29522"``); the window
  works through that server too, so its commands queue with FLEX's and wait
  while a FLEX run holds the d-scan;
* the station's d-scan, when FLEX opens the device itself (``driver = "sphere.dscan"``);
* the simulation, with ``--sim`` (served the same way).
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
from flex.gui.widgets import FlexBadge, FlexLinkBadge, LogPanel, StatusChip, StatusRow, badge, muted

from .. import paths
from .compressor import CompressorTab
from .live import LiveTab
from .scan import ScanTab
from .session import Session

log = logging.getLogger("flex_dscan")
DRIVER = "flex_drivers.sphere.dscan.DScan"
CLIENT = "d-scan app"
#: where the app serves its d-scan to FLEX (events on the next port)
PORT = 29522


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
        if session.server is not None:  # ours, served to FLEX
            self.flex = FlexLinkBadge(session.server)
        else:  # working through FLEX, or FLEX released the d-scan to this window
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
        if session.server is not None:
            where = f"this app, which serves it to FLEX on port {session.server.port}"
        elif session.station_name:
            where = f"FLEX station {session.station_name}"
        else:
            where = "this app (FLEX is not running the d-scan)"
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
    def __init__(self, dscan, *, sim: bool, station=None, server=None):
        super().__init__()
        where = f" · FLEX station {station.name}" if station is not None and server is None else ""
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

        self.session = Session(dscan, sim=sim, station=station, server=server)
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
        if server is not None:  # a FLEX run holds the d-scan: its commands win, ours wait
            self.strip.flex.held.connect(lambda who: bar.showMessage(
                f"{who} is using the d-scan: changes from here wait until it ends" if who
                else "The FLEX run ended", 10000))

        self.session.state_changed.connect(lambda _: self._refresh())
        self._refresh()
        log.info("d-scan app started%s%s; data -> %s", " (SIMULATED)" if sim else "",
                 f", serving to FLEX on port {server.port}" if server is not None
                 else f" through FLEX station '{station.name}'" if station is not None else "", paths.session_dir())
        self._clock = QTimer(self)
        self._clock.timeout.connect(self._refresh)
        self._clock.start(2000)

    def _refresh(self) -> None:
        self.strip.refresh()
        self.status_tab.refresh()

    def closeEvent(self, ev) -> None:
        task = (self.session.state.get("task") or {})
        held = self.session.server.lease() if self.session.server is not None else None
        if held:
            answer = QMessageBox.question(self, "Quit", f"{held} is using the d-scan. Quitting closes "
                                          "the device, and the run will fail. Quit anyway?")
            if answer != QMessageBox.Yes:
                ev.ignore()
                return
        elif task.get("status") == "running" and (self.session.station is None or self.session.server is not None):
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
    """(dscan, sim, station, server).

    With ``--station``, or when this PC's FLEX opens the d-scan itself, the window works
    through that station. Otherwise the app opens the device (or the simulation), serves it
    on ``--port`` for FLEX, and the window works through that server too.
    """
    from flex.appkit import AppServer, find_on_station
    from flex_drivers.sphere.dscan import DScan

    unit = getattr(args, "unit", "stage")
    if not args.sim:
        found = find_on_station(DRIVER, args.station, client=CLIENT)
        if found is not None:
            station, name = found
            dscan = station.instruments[name]
            return dscan, bool(dscan.state().get("sim")), station, None
        if args.station:
            raise LookupError(f"No d-scan on the FLEX station at {args.station}")
    device = DScan.simulated("dscan", unit=unit) if args.sim else DScan("dscan", args.serial, unit=unit)
    if not args.port:
        return device, args.sim, None, None
    try:
        server = AppServer("d-scan", {"dscan": device}, args.port)
    except Exception:
        device.close()
        raise
    server.announce(CLIENT)
    station = server.connect("d-scan window")
    return station.instruments["dscan"], args.sim, station, server


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="d-scan: opens the device and serves it to FLEX on its port; "
                                             "the window keeps working while FLEX runs")
    ap.add_argument("--sim", action="store_true", help="the simulation instead of the device")
    ap.add_argument("--headless", action="store_true", help="no window: serve the d-scan until Ctrl+C")
    ap.add_argument("--port", type=int, default=PORT, help=f"port served to FLEX (default {PORT}; 0: none)")
    ap.add_argument("--station", default="", help="a FLEX station on another PC, e.g. tcp://pc:29500")
    ap.add_argument("--serial", default="", help="the d-scan's serial number (default: the first found)")
    ap.add_argument("--unit", choices=("stage", "insertion"), default="stage",
                    help="positions in mm of stage travel (default) or of glass inserted; "
                         "through FLEX, the station's setting applies")
    return ap


def headless(args) -> int:
    """The d-scan without a window: opened and served to FLEX until Ctrl+C."""
    import time

    dscan, sim, station, server = open_dscan(args)
    if server is None:
        print("Nothing to serve: FLEX opens the d-scan itself, or --port 0.", file=sys.stderr)
        if station is not None:
            station.close()
        return 1
    station.close()
    print(f"d-scan{' (simulated)' if sim else ''} serving on {server.address}. Ctrl+C to stop.", flush=True)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        device = server.station.instruments["dscan"]
        server.close()
        device.close()
    return 0


def main(argv=None) -> None:
    from flex.appkit import AppRunning

    args = _parser().parse_args(argv)
    if args.headless:
        sys.exit(headless(args))
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("d-scan")
    theme.apply(app)
    try:
        dscan, sim, station, server = open_dscan(args)
    except AppRunning as e:
        QMessageBox.critical(None, "d-scan", str(e))
        sys.exit(1)
    except Exception as e:
        QMessageBox.critical(None, "d-scan", f"{e}\n\nStart with --sim to use the simulation.")
        sys.exit(1)
    win = MainWindow(dscan, sim=sim, station=station, server=server)
    win.show()
    sys.exit(app.exec())
