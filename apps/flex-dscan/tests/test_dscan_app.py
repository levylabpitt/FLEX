"""The app's window on the simulation, serving its d-scan to a FLEX station."""

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from flex.client import connect  # noqa: E402
from flex.config import FlexConfig  # noqa: E402
from flex.gui import theme  # noqa: E402
from flex.server import StationServer  # noqa: E402
from flex.station import Station  # noqa: E402
from flex_dscan import APP  # noqa: E402
from flex_dscan.gui.app import MainWindow, serve  # noqa: E402


@pytest.fixture(scope="module")
def qt():
    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    return app


@pytest.fixture(autouse=True)
def isolated_data(tmp_path, monkeypatch):
    config = tmp_path / "flex.toml"
    config.write_text("[data]\n" + f'root = "{tmp_path.as_posix()}"\n'
                      "[server]\nport = 1\n", encoding="utf-8")  # no station on this PC
    monkeypatch.setenv("FLEX_CONFIG", str(config))


def pump(app, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_for(app, condition, timeout=20):
    end = time.monotonic() + timeout
    while not condition() and time.monotonic() < end:
        pump(app, 0.05)
    return condition()


def every_tab(app, win):
    for i in range(win.tabs.count()):
        win.tabs.setCurrentIndex(i)
        pump(app, 0.2)


def close(app, win):
    win.close()
    win.deleteLater()
    pump(app, 0.2)


def test_the_app_is_registered():
    assert APP["module"] == "flex_dscan" and APP["guide"] == "guide.md"


@pytest.fixture
def app(qt):
    server = serve(True, port=None, time_scale=0.01)
    win = MainWindow(server, sim=True)
    win.show()
    yield win, server
    assert "ERROR" not in win.log_panel.toPlainText()
    win.close()
    win.deleteLater()
    pump(qt, 0.2)


def test_the_window_measures_and_retrieves(qt, app):
    win, _ = app
    session = win.session
    assert wait_for(qt, lambda: session.state.get("connected"))
    spectra = []
    session.spectrum.connect(lambda which, wl, counts: spectra.append(which))
    assert wait_for(qt, lambda: "shg" in set(spectra))
    assert "linear" not in spectra and session.state["has_linear"] is False  # like the lab's d-scan
    session.run("Move", lambda ctx: session.dscan.move_to(51.0))
    assert wait_for(qt, lambda: abs((session.state.get("position_mm") or 0) - 51.0) < 1e-3)

    retrievals = []
    session.retrieval_result.connect(lambda r: retrievals.append(r))
    session.run("Scan", lambda ctx: session.dscan.start_scan())
    assert wait_for(qt, lambda: session.last_scan is not None and session.last_scan.get("trace") is not None)
    session.run("Retrieve", lambda ctx: session.dscan.start_retrieval(100))
    assert wait_for(qt, lambda: any(r is not None for r in retrievals))
    assert session.last_retrieval["pulse"].size > 0
    every_tab(qt, win)


def test_served_to_flex(qt, app):
    """FLEX's station lists the app as flex.remote; while a FLEX run holds it the window's
    changes are refused, and what the run does shows in the window."""
    win, server = app
    session = win.session
    assert wait_for(qt, lambda: session.state.get("connected"))
    st = Station.load(FlexConfig.model_validate(
        {"lab": {"station": "montana"},
         "instruments": {"dscan": {"driver": "flex.remote", "address": server.address}}}))
    main = StationServer(st)
    main.start()
    run = connect(f"tcp://127.0.0.1:{main.port}", client="run 9")
    try:
        run.dscan.move_to(3.5)
        assert wait_for(qt, lambda: abs((session.state.get("position_mm") or 0) - 3.5) < 1e-3)
        run.request("leaseAcquire", holder="run 9", token="T", ttl=30)
        assert wait_for(qt, lambda: server.lease() == "run 9 on FLEX station montana")
        with pytest.raises(RuntimeError, match="in use by run 9"):
            session.dscan.move_to(1.0)
        run.request("leaseRelease", token="T")
        assert wait_for(qt, lambda: server.lease() is None)
        run.dscan.start_scan()
        assert wait_for(qt, lambda: session.last_scan is not None and session.last_scan.get("trace") is not None)
    finally:
        run.close()
        main.stop()
        st.close()
