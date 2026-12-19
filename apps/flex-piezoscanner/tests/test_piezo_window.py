"""The PiezoScanner window serves its engine to FLEX, shows FLEX's scans and locks during runs."""

import os
import time

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("PYQTGRAPH_QT_LIB", "PySide6")

from PySide6.QtCore import QCoreApplication  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from flex.client import connect  # noqa: E402
from flex.config import FlexConfig  # noqa: E402
from flex.server import StationServer  # noqa: E402
from flex.station import Station  # noqa: E402

PORT = 39530


@pytest.fixture
def qt(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))  # config.yaml, lock and position file
    config = tmp_path / "flex.toml"
    config.write_text("[server]\nport = 1\n", encoding="utf-8")  # no FLEX on this PC
    monkeypatch.setenv("FLEX_CONFIG", str(config))
    app = QApplication.instance() or QApplication([])
    QCoreApplication.setOrganizationName("LevyLabTest")
    QCoreApplication.setApplicationName(f"PiezoWindowTest{os.getpid()}")
    return app


def pump(app, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_for(app, condition, timeout=15.0):
    end = time.monotonic() + timeout
    while not condition() and time.monotonic() < end:
        pump(app, 0.05)
    return condition()


def test_the_window_shows_flex_and_locks_during_its_runs(qt):
    from flex_piezoscanner.gui.main_window import MainWindow

    win = MainWindow(port=PORT, simulate=True)
    win.show()
    st = main = run = None
    try:
        assert win.server is not None and win.server.port == PORT
        st = Station.load(FlexConfig.model_validate(
            {"lab": {"station": "montana"},
             "instruments": {"piezo": {"driver": "flex.remote", "address": f"tcp://localhost:{PORT}"}}}))
        main = StationServer(st, port=None, token="", monitor={})
        main.start()
        run = connect(f"tcp://127.0.0.1:{main.port}", client="run 7")

        run.request("leaseAcquire", holder="run 7", token="T", ttl=30)
        run._auth["lease"] = "T"
        assert wait_for(qt, lambda: win._held == "run 7 on FLEX station montana")
        assert not win.sidebar.btn_start.isEnabled() and "locked" in win.flex_badge.text()
        win.move({"x": 1.0})  # refused while the run holds the scanner
        pump(qt, 0.3)
        assert win.position["x"] == 0.0

        seen = []
        win.bridge.lines_ready.connect(lambda lines: seen.append(bool(win._session and win._session.get("external"))))
        run.piezo.start_scan(center=[5, 5], size=[1, 1], pixels=32, line_time=0.03, save=False)
        assert wait_for(qt, lambda: seen and all(seen))  # FLEX's scan builds in the window
        stack = win._session["stack"]
        assert wait_for(qt, lambda: run.piezo.task()["status"] != "running", 30)
        assert wait_for(qt, lambda: win._session is None)
        assert np.isfinite(stack).all()

        run.request("leaseRelease", token="T")
        assert wait_for(qt, lambda: win._held == "")
        assert win.sidebar.btn_start.isEnabled()
        win.move({"x": 4.0})
        assert wait_for(qt, lambda: abs(run.piezo.x() - 4.0) < 1e-9)
    finally:
        if run is not None:
            run.close()
        if main is not None:
            main.stop()
            st.close()
        win.close()
        pump(qt, 0.3)
