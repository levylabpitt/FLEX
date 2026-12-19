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
        assert (st.shaper.hw.levels_a == 1234).all()
        every_tab(qt, win)
        assert "ERROR" not in win.log_panel.toPlainText()
        clients = {c["client"] for c in found[0].describe()["clients"]}
        assert "Pulse shaper app" in clients
    finally:
        close(qt, win)
    assert (st.shaper.hw.levels_a == 0).all()  # quitting with "Reset SLM" reached the station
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
        assert not (st.shaper.hw.levels_a == 999).any()
        assert "in use by run-3" in win.log_panel.toPlainText()
        found[0].request("leaseRelease", token="t")
    finally:
        close(qt, win)
    found[0].close()


def test_through_flex_when_flex_opens_the_instruments_itself(station):
    _, address = station

    class Args:
        sim = False
        port = 0

    Args.station = address
    sim, used, server, refusal = choose_mode(Args)
    assert refusal == "" and server is None and used is not None and sim is True  # the station's shaper is simulated
    used[0].close()


def test_the_app_serves_its_shaper_to_flex(qt):
    """The app opens the parts and serves the shaper; FLEX lists it as flex.remote, and a
    FLEX run's lease refuses the window's changes."""
    from flex.client import RemoteStation

    class Args:
        sim, port, station = True, 39524, ""

    sim, used, server, refusal = choose_mode(Args)
    assert refusal == "" and server is not None and server.port == 39524
    win = MainWindow(sim=sim, station=used, server=server)
    win.show()
    settle(qt, win)
    main = st = None
    try:
        assert wait_for(qt, lambda: win.sys.state.get("spec") and win.sys.state.get("slm"))
        shaper = server.station.instruments["shaper"]
        st = Station.load(FlexConfig.model_validate(
            {"lab": {"station": "montana"},
             "instruments": {"shaper": {"driver": "flex.remote", "address": "tcp://localhost:39524"}}}))
        main = StationServer(st)
        main.start()
        run = RemoteStation(f"tcp://127.0.0.1:{main.port}", client="run 5")
        run.shaper.set_levels(120, 0)
        assert (shaper.hw.levels_a == 120).all()
        run.request("leaseAcquire", holder="run 5", token="T", ttl=30)
        assert wait_for(qt, lambda: server.lease() == "run 5 on FLEX station montana")
        win.sys.run("levels", lambda hw, ctx: hw.rig.set_levels(999, 0))
        settle(qt, win)
        assert not (shaper.hw.levels_a == 999).any()
        assert "in use by run 5" in win.log_panel.toPlainText()
        run.request("leaseRelease", token="T")
        run.close()
    finally:
        if main is not None:
            main.stop()
            st.close()
        close(qt, win)
        used[0].close()
        server.close()
        shaper.close()
