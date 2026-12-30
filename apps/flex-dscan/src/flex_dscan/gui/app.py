"""The d-scan app: opens the device, serves it to FLEX, and shows it in a window.

The window works through the app's own server, so its commands queue with FLEX's and
are refused while a run holds the d-scan.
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

from flex.appkit import AppRunning, AppServer
from flex.gui import theme
from flex.gui.widgets import FlexBadge, LogPanel, StatusChip, StatusRow, badge, muted

from .. import PORT, paths
from .compressor import CompressorTab
from .live import LiveTab
from .scan import ScanTab
from .session import Session

log = logging.getLogger("flex_dscan")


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
        self.flex = FlexBadge(session.server)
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
        lay.addWidget(muted(f"Served to FLEX on port {session.server.port}. Saved data and the session log: "
                            f"{paths.session_dir()}"))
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
    def __init__(self, server: AppServer, *, sim: bool):
        super().__init__()
        self.setWindowTitle("d-scan" + (" (simulated)" if sim else ""))
        self.resize(1500, 920)

        self.log_panel = LogPanel()
        log.addHandler(self.log_panel.handler)
        self._file_log = logging.FileHandler(paths.session_dir() / f"session_{datetime.now():%H%M%S}.log",
                                             encoding="utf-8")
        self._file_log.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(self._file_log)
        log.setLevel(logging.INFO)
        logging.getLogger("flex.gui").addHandler(self.log_panel.handler)

        self.session = Session(server, sim=sim)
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
        self.strip.flex.held.connect(lambda who: bar.showMessage(
            f"{who} is using the d-scan: changes from here are refused until it ends" if who
            else "The FLEX run ended", 10000))

        self.session.state_changed.connect(lambda _: self._refresh())
        self._refresh()
        log.info("d-scan started%s, serving to FLEX on port %d; data -> %s", " (SIMULATED)" if sim else "",
                 server.port, paths.session_dir())
        self._clock = QTimer(self)
        self._clock.timeout.connect(self._refresh)
        self._clock.start(2000)

    def _refresh(self) -> None:
        self.strip.refresh()
        self.status_tab.refresh()

    def closeEvent(self, ev) -> None:
        task = (self.session.state.get("task") or {})
        held = self.session.server.lease()
        if held:
            answer = QMessageBox.question(self, "Quit", f"{held} is using the d-scan. Quitting closes "
                                          "the device, and the run will fail. Quit anyway?")
            if answer != QMessageBox.Yes:
                ev.ignore()
                return
        elif task.get("status") == "running":
            answer = QMessageBox.question(self, "Quit", f"A {task['kind']} is running. Cancel it and quit?")
            if answer != QMessageBox.Yes:
                ev.ignore()
                return
        self.session.shutdown()
        log.removeHandler(self.log_panel.handler)
        log.removeHandler(self._file_log)
        self._file_log.close()
        ev.accept()


def serve(sim: bool, port: int | None = PORT, **options) -> AppServer:
    """The device (or the simulation) opened, and served to FLEX."""
    from flex_drivers.sphere.dscan import DScan

    device = DScan.simulated("dscan", **options) if sim else DScan("dscan", **options)
    return AppServer("d-scan", {"dscan": device}, port)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="d-scan: the device, served to FLEX")
    ap.add_argument("--sim", action="store_true", help="the simulation instead of the device")
    ap.add_argument("--headless", action="store_true", help="no window: serve until Ctrl+C")
    ap.add_argument("--port", type=int, default=PORT, help=f"port served to FLEX (default {PORT})")
    ap.add_argument("--serial", default="", help="the d-scan's serial number (default: the first found)")
    ap.add_argument("--unit", choices=("stage", "insertion"), default="stage",
                    help="positions in mm of stage travel (default) or of glass inserted")
    args = ap.parse_args(argv)
    options = {"serial_number": args.serial, "unit": args.unit}
    if args.headless:
        try:
            server = serve(args.sim, args.port, **options)
        except AppRunning as e:
            sys.exit(str(e))
        server.wait()
        server.close()
        return
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("d-scan")
    theme.apply(app)
    theme.use_icon(app, "flex_dscan")
    try:
        server = serve(args.sim, args.port, **options)
    except Exception as e:
        hint = "" if isinstance(e, AppRunning) else "\n\nStart with --sim to use the simulation."
        QMessageBox.critical(None, "d-scan", f"{e}{hint}")
        sys.exit(1)
    win = MainWindow(server, sim=args.sim)
    win.show()
    sys.exit(app.exec())
