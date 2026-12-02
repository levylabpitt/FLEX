"""The desktop app, headless: on its own with the simulator, and through a FLEX station."""

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from flex.config import FlexConfig  # noqa: E402
from flex.server import StationServer  # noqa: E402
from flex.station import Station  # noqa: E402
from flex_pulse_shaper import paths  # noqa: E402
from flex_pulse_shaper.gui import theme  # noqa: E402
from flex_pulse_shaper.gui.app import MainWindow, choose_mode  # noqa: E402
from flex_pulse_shaper.station import find_station_shaper  # noqa: E402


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


def close(app, win):
    win.sys.shutdown(reset_slm=True)
    win.deleteLater()
    pump(app, 0.2)


def test_on_its_own_with_the_simulator(qt):
    win = MainWindow(sim=True)
    win.show()
    settle(qt, win)
    try:
        assert win.sys.state["spec"] and win.sys.state["slm"] and win.sys.station_name is None
        assert wait_for(qt, lambda: win.sys.last is not None)  # live spectrum
        assert win.sys.pixelmap is not None and win.sys.cal is not None  # the shipped calibration
        every_tab(qt, win)
        assert "ERROR" not in win.log_panel.toPlainText()
    finally:
        close(qt, win)


@pytest.fixture
def station():
    st = Station.load(FlexConfig.model_validate(
        {"instruments": {"shaper": {"driver": "pulse_shaper", "simulate": True}}}))
    server = StationServer(st)
    server.start()
    yield st, f"tcp://127.0.0.1:{server.port}"
    server.stop()
    st.close()


def test_through_a_flex_station(qt, station):
    st, address = station
    found = find_station_shaper(address)
    assert found is not None and found[1] == "shaper"
    win = MainWindow(sim=True, station=found)
    win.show()
    settle(qt, win)
    try:
        assert win.sys.station_name == st.name and win.sys.state["station"] == "shaper"
        assert win.strip.flex.isVisibleTo(win.strip)
        assert wait_for(qt, lambda: win.sys.last is not None)  # live spectrum from the station
        # an SLM change made in the app happens on the station's shaper
        win.sys.run("levels", lambda hw, ctx: hw.rig.set_levels(1234, 0))
        settle(qt, win)
        assert (st.shaper.rig.levels_a == 1234).all()
        every_tab(qt, win)
        assert "ERROR" not in win.log_panel.toPlainText()
        clients = {c["client"] for c in found[0].describe()["clients"]}
        assert "Pulse shaper app" in clients
    finally:
        close(qt, win)
    assert (st.shaper.rig.levels_a == 0).all()  # quitting with "Reset SLM" reached the station
    found[0].close()


def test_during_a_run_changes_from_the_app_are_refused_and_shown(qt, station):
    st, address = station
    found = find_station_shaper(address)
    win = MainWindow(sim=True, station=found)
    win.show()
    settle(qt, win)
    try:
        found[0].request("leaseAcquire", holder="run-3", token="t", ttl=30)
        win.sys.run("levels", lambda hw, ctx: hw.rig.set_levels(999, 0))
        settle(qt, win)
        assert not (st.shaper.rig.levels_a == 999).any()
        assert "in use by run-3" in win.log_panel.toPlainText()
        found[0].request("leaseRelease", token="t")
    finally:
        close(qt, win)
    found[0].close()


def test_the_app_never_opens_the_instruments_while_flex_holds_them(station, monkeypatch):
    _, address = station

    class Args:
        sim = False
        standalone = True

    Args.station = address
    sim, used, refusal = choose_mode(Args)
    assert used is None and "FLEX is running this pulse shaper" in refusal
    Args.standalone = False
    sim, used, refusal = choose_mode(Args)
    assert refusal == "" and used is not None and sim is True  # the station's shaper is simulated
    used[0].close()
