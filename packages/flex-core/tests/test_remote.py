"""flex.remote: a station uses an instrument another program owns and serves (AppServer)."""

from __future__ import annotations

import time

import pytest

from flex.appkit import AppRunning, AppServer, announce_to_flex, flex_link
from flex.client import RemoteStation
from flex.config import FlexConfig
from flex.instrument.simulated import DemoSource
from flex.server import StationServer
from flex.station import Station


def wait_for(condition, timeout=5.0):
    end = time.monotonic() + timeout
    while not condition() and time.monotonic() < end:
        time.sleep(0.05)
    return condition()


@pytest.fixture
def app():
    source = DemoSource("src")
    server = AppServer("Demo app", {"src": source}, None)
    yield server, source
    server.close()
    source.close()


def flex_station(address: str, **extra) -> tuple[Station, StationServer]:
    st = Station.load(FlexConfig.model_validate(
        {"lab": {"station": "main"},
         "instruments": {"src": {"driver": "flex.remote", "address": address, **extra}}}))
    server = StationServer(st, port=None, token="", monitor={})
    server.start()
    return st, server


def test_the_station_uses_the_apps_instrument(app):
    served, source = app
    st, server = flex_station(served.address)
    try:
        remote = st.instruments["src"]
        assert remote.app == "Demo app" and remote.address == served.address
        client = RemoteStation(f"tcp://127.0.0.1:{server.port}", client="test")
        client.src.voltage(0.4)  # a parameter
        assert source.values["voltage"] == 0.4
        client.src.ramp(0.1, rate=5)  # an operation (a write), within the app's own limits
        assert source.values["voltage"] == pytest.approx(0.1)
        assert client.src.measure_iv(points=3)["voltage"][-1] == pytest.approx(0.1)
        # reads and writes are known as such, so the lease rules apply to them
        assert remote.methods()["ramp"]["read"] is False and remote.methods()["measure_iv"]["read"] is True
        client.close()
    finally:
        server.stop()
        st.close()


def test_a_run_holding_the_station_holds_the_app(app):
    served, source = app
    st, server = flex_station(served.address)
    window = served.connect("Demo window")
    run = RemoteStation(f"tcp://127.0.0.1:{server.port}", client="run 3")
    try:
        run.request("leaseAcquire", holder="run 3", token="T", ttl=30)
        assert wait_for(lambda: served.lease() == "run 3 on FLEX station main")
        with pytest.raises(Exception, match="in use by run 3"):
            window.src.voltage(0.9)  # the app's window waits for the run
        assert window.src.voltage() == 0.0  # reads stay open
        run._auth["lease"] = "T"
        run.src.voltage(0.5)  # the run's own writes go through
        assert source.values["voltage"] == 0.5
        run.request("leaseRelease", token="T")
        assert wait_for(lambda: served.lease() is None)
        window.src.voltage(0.7)
        assert source.values["voltage"] == 0.7
    finally:
        for c in (run, window):
            c.close()
        server.stop()
        st.close()


def test_a_lease_that_runs_out_makes_the_app_safe(app):
    """If FLEX's station dies holding the app, the app's own server expires the lease and
    makes the instrument safe."""
    served, source = app
    calls = []
    source.make_safe = lambda: calls.append("safe")
    token = "gone"
    link = served.connect("dead station")
    link.request("leaseAcquire", holder="run 4 on FLEX station main", token=token, ttl=0.3)
    time.sleep(0.5)
    assert served.lease() is None
    link.describe()  # any request lets the server notice the expired lease
    assert wait_for(lambda: calls == ["safe"])
    link.close()


def test_an_app_that_is_not_running_fails_to_load_and_connects_later(tmp_path, monkeypatch):
    port = 39561
    st, server = flex_station(f"tcp://localhost:{port}")
    config = tmp_path / "flex.toml"
    config.write_text(f'[server]\nport = {server.port}\n[instruments.src]\ndriver = "flex.remote"\n'
                      f'address = "tcp://localhost:{port}"\n', encoding="utf-8")
    monkeypatch.setenv("FLEX_CONFIG", str(config))
    source = DemoSource("src")
    served = None
    try:
        assert "no app answers" in st.failed["src"]
        assert flex_link(port)["state"] == "failed"
        served = AppServer("Demo app", {"src": source}, port)
        assert announce_to_flex(port) == ["src"]  # what the app does when it starts
        assert "src" in st.instruments and not st.failed
        assert flex_link(port) == {"state": "connected", "station": "main", "instrument": "src", "error": None}
        assert flex_link(port + 5)["state"] == "absent"
    finally:
        if served is not None:
            served.close()
        source.close()
        server.stop()
        st.close()


def test_the_port_of_a_running_app_is_refused(app):
    served, _ = app
    with pytest.raises(AppRunning, match="already running"):
        AppServer("Demo app", {"src": DemoSource("other")}, served.port)


def test_an_app_serving_several_instruments_needs_a_name():
    a, b = DemoSource("a"), DemoSource("b")
    served = AppServer("Two", {"a": a, "b": b}, None)
    try:
        st = Station.load(FlexConfig.model_validate(
            {"instruments": {"x": {"driver": "flex.remote", "address": served.address},
                             "y": {"driver": "flex.remote", "address": served.address, "instrument": "b"}}}))
        assert "say which" in st.failed["x"] and st.instruments["y"]._remote_name == "b"
        st.close()
    finally:
        served.close()
