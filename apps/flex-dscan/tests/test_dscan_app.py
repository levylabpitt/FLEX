"""The desktop app, headless: on its own with the simulation, and through a FLEX station."""

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from flex.config import FlexConfig  # noqa: E402
from flex.gui import theme  # noqa: E402
from flex.server import StationServer  # noqa: E402
from flex.station import Station  # noqa: E402
from flex_drivers.sphere.dscan import DScan  # noqa: E402
from flex_dscan import APP  # noqa: E402
from flex_dscan.gui.app import MainWindow, open_dscan  # noqa: E402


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


class Args:
    sim = False
    standalone = False
    station = ""
    serial = ""


def test_the_app_is_registered():
    assert APP["module"] == "flex_dscan" and APP["guide"] == "guide.md"


def test_on_its_own_with_the_simulation(qt):
    win = MainWindow(DScan.simulated("dscan", time_scale=0.01), sim=True)
    win.show()
    try:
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
        assert "ERROR" not in win.log_panel.toPlainText()
    finally:
        close(qt, win)


@pytest.fixture
def station():
    st = Station.load(FlexConfig.model_validate({"instruments": {"dscan": {"driver": "sphere.dscan", "simulate": True,
                                                                           "time_scale": 0.01}}}))
    server = StationServer(st)
    server.start()
    yield st, f"tcp://127.0.0.1:{server.port}"
    server.stop()
    st.close()


def test_through_a_flex_station(qt, station):
    st, address = station
    args = Args()
    args.station = address
    dscan, sim, remote = open_dscan(args)
    assert sim is True and remote is not None
    win = MainWindow(dscan, sim=sim, station=remote)
    win.show()
    try:
        session = win.session
        assert session.station_name == st.name
        assert wait_for(qt, lambda: session.state.get("connected"))
        session.run("Move", lambda ctx: session.dscan.move_to(2.25))
        assert wait_for(qt, lambda: abs(st.dscan.state()["position_mm"] - 2.25) < 1e-3)
        # a scan started on the station (a run, an agent) shows up in the app
        st.dscan.start_scan()
        assert wait_for(qt, lambda: session.last_scan is not None and session.last_scan.get("trace") is not None)
        every_tab(qt, win)
        assert "ERROR" not in win.log_panel.toPlainText()
        assert "d-scan app" in {c["client"] for c in remote.describe()["clients"]}
    finally:
        close(qt, win)


def test_the_app_never_opens_the_device_while_flex_holds_it(station):
    _, address = station
    args = Args()
    args.station = address
    args.standalone = True
    with pytest.raises(RuntimeError, match="FLEX is running 'dscan'"):
        open_dscan(args)


def test_a_station_without_a_dscan_is_reported():
    st = Station.load(FlexConfig.model_validate(
        {"instruments": {"sim": {"driver": "flex.instrument:SimulatedInstrument"}}}))
    server = StationServer(st)
    server.start()
    try:
        args = Args()
        args.station = f"tcp://127.0.0.1:{server.port}"
        with pytest.raises(LookupError, match="No DScan"):
            open_dscan(args)
    finally:
        server.stop()
        st.close()
