"""The app's window on the simulator, serving its shaper to a FLEX station."""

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
from flex_pulse_shaper import paths  # noqa: E402
from flex_pulse_shaper.gui.app import MainWindow, serve  # noqa: E402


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
    paths.root.cache_clear()
    paths.calibration_dir.cache_clear()
    yield
    paths.root.cache_clear()
    paths.calibration_dir.cache_clear()


def pump(app, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def settle(app, win, timeout=30):
    end = time.monotonic() + timeout
    pump(app, 0.3)
    while win.sys._callbacks and time.monotonic() < end:
        pump(app, 0.1)


def wait_for(app, condition, timeout=15):
    end = time.monotonic() + timeout
    while not condition() and time.monotonic() < end:
        pump(app, 0.1)
    return condition()


def every_tab(app, win):
    for i in range(win.tabs.count()):
        win.tabs.setCurrentIndex(i)
        pump(app, 0.2)


def test_the_app_serves_its_shaper_to_flex(qt):
    """The window works on the simulator, FLEX lists it as flex.remote, and a FLEX run's
    lease refuses the window's changes."""
    server = serve(sim=True, port=None)
    win = MainWindow(server)
    win.show()
    settle(qt, win)
    shaper = server.station.shaper
    main = st = run = None
    try:
        assert wait_for(qt, lambda: win.sys.state["spec"] and win.sys.state["slm"])
        assert wait_for(qt, lambda: win.sys.last is not None)  # live spectrum
        assert win.sys.pixelmap is not None and win.sys.cal is not None  # the shipped calibration
        every_tab(qt, win)
        assert "ERROR" not in win.log_panel.toPlainText()

        st = Station.load(FlexConfig.model_validate(
            {"lab": {"station": "montana"},
             "instruments": {"shaper": {"driver": "flex.remote", "address": server.address}}}))
        main = StationServer(st)
        main.start()
        run = connect(f"tcp://127.0.0.1:{main.port}", client="run 5")
        run.shaper.set_levels(120, 0)
        assert (shaper.hw.levels_a == 120).all()
        run.request("leaseAcquire", holder="run 5", token="T", ttl=30)
        assert wait_for(qt, lambda: server.lease() == "run 5 on FLEX station montana")
        win.sys.run("levels", lambda hw, ctx: hw.rig.set_levels(999, 0))
        settle(qt, win)
        assert not (shaper.hw.levels_a == 999).any()
        assert "in use by run 5" in win.log_panel.toPlainText()
        run.request("leaseRelease", token="T")
        assert wait_for(qt, lambda: server.lease() is None)
    finally:
        if run is not None:
            run.close()
        if main is not None:
            main.stop()
            st.close()
        win.sys.shutdown(reset_slm=True)
        win.deleteLater()
        pump(qt, 0.2)
    assert (shaper.hw.levels_a == 0).all() and shaper.hw.slm is None  # reset, then closed
