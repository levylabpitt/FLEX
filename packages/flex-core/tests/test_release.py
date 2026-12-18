"""Releasing an instrument for another program, and acquiring it again."""

import queue

import pytest

from flex.appkit import flex_status
from flex.client import connect
from flex.config import FlexConfig
from flex.instrument import SimulatedInstrument
from flex.protocols import ZMQInstrumentError
from flex.server import StationServer
from flex.station import Station

from test_composite import CONFIG as COMPOSITE

OPEN: set[str] = set()  # the "hardware" each Device holds, as a second program would see it


class Device(SimulatedInstrument):
    """Holds its hardware from construction until close, like a real driver."""

    def __init__(self, name="device", fail: bool = False):
        if fail or name in OPEN:
            raise ConnectionError(f"{name}: hardware busy")
        super().__init__(name)
        self.add_sim_parameter("level", unit="V")
        OPEN.add(name)

    def close(self) -> None:
        OPEN.discard(self.name)


CONFIG = {"instruments": {"device": {"driver": "test_release:Device"},
                          "other": {"simulate": True}}}


@pytest.fixture
def served():
    OPEN.clear()
    station = Station.load(FlexConfig.model_validate(CONFIG))
    server = StationServer(station)
    server.start()
    remote = connect(f"tcp://127.0.0.1:{server.port}", timeout=3.0)
    yield station, server, remote
    remote.close()
    server.stop()
    station.close()


def test_release_closes_the_hardware_and_acquire_opens_it_again(served):
    station, _, remote = served
    remote.device.level(0.5)
    assert remote.release("device") == ["device"]
    assert "device" not in OPEN  # another program could open it now
    info = remote.describe()
    assert "device" not in info["instruments"] and set(info["released"]) == {"device"}
    assert info["released"]["device"]["classes"] == {"device": "test_release.Device"}

    with pytest.raises(ZMQInstrumentError, match="device is released from FLEX"):
        remote.device.level()
    assert remote.other.idn()  # the rest of the station carries on

    assert remote.acquire("device") == ["device"]
    assert "device" in OPEN and station.device is not None
    remote.device.level(0.25)  # the existing proxy works again
    assert remote.describe()["released"] == {}


def test_acquire_while_another_program_has_the_hardware_fails_and_stays_released(served):
    station, _, remote = served
    remote.release("device")
    OPEN.add("device")  # the app opened it
    with pytest.raises(ZMQInstrumentError, match="hardware busy"):
        remote.acquire("device")
    assert set(remote.describe()["released"]) == {"device"}
    OPEN.discard("device")  # the app closed
    remote.acquire("device")
    assert "device" in station.instruments


def test_release_and_acquire_are_refused_during_a_run(served):
    _, _, remote = served
    remote._link.call("leaseAcquire", {"holder": "run-7", "token": "t", "ttl": 30})
    with pytest.raises(ZMQInstrumentError, match="in use by run-7"):
        remote.release("device")
    remote._link.call("leaseRelease", {"token": "t"})
    remote.release("device")


def test_safe_skips_a_released_instrument(served):
    _, _, remote = served
    remote.release("device")
    remote.safe()  # never refused, and does not touch what another program has
    assert remote.request("safe", instrument="device") == []


def test_release_and_acquire_are_published(served):
    _, _, remote = served
    seen: queue.Queue = queue.Queue()
    remote.subscribe(seen.put, events=("instrument.",))
    import time

    time.sleep(0.2)  # let the subscription connect
    remote.release("device")
    remote.acquire("device")
    events = [seen.get(timeout=2)["event"] for _ in range(2)]
    assert events == ["instrument.released", "instrument.acquired"]


def test_unknown_names_are_refused(served):
    _, _, remote = served
    with pytest.raises(ZMQInstrumentError, match="No instrument 'nope'"):
        remote.release("nope")


def test_a_failed_instrument_can_be_retried():
    OPEN.clear()
    OPEN.add("device")  # busy at start-up
    station = Station.load(FlexConfig.model_validate(CONFIG))
    try:
        assert "device" in station.failed
        OPEN.discard("device")
        assert station.acquire("device") == ["device"]
        assert station.failed == {} and "device" in station.instruments
    finally:
        station.close()


def test_a_composite_is_released_with_its_parts():
    station = Station.load(FlexConfig.model_validate(COMPOSITE))
    server = StationServer(station)
    server.start()
    remote = connect(f"tcp://127.0.0.1:{server.port}", timeout=3.0)
    try:
        with pytest.raises(ZMQInstrumentError, match="lamp is part of bench: release bench instead"):
            remote.release("lamp")
        assert remote.release("bench") == ["bench", "lamp", "meter"]
        with pytest.raises(ZMQInstrumentError, match="lamp is released from FLEX with bench"):
            remote.lamp.level()
        assert remote.acquire("bench") == ["lamp", "meter", "bench"]
        assert station.owners == {"lamp": "bench", "meter": "bench"}
        assert remote.bench.illuminate(2.0) == 4.0
        assert server._workers["lamp"] is server._workers["bench"]  # one worker again
    finally:
        remote.close()
        server.stop()
        station.close()


def test_only_instruments_from_flex_toml_can_be_released():
    station = Station({"loose": SimulatedInstrument("loose")})
    with pytest.raises(ValueError, match="not in flex.toml"):
        station.release("loose")


def test_flex_status_reports_held_released_and_absent(served, monkeypatch):
    _, server, remote = served
    address = f"tcp://127.0.0.1:{server.port}"
    status = flex_status("test_release.Device", address)
    assert status["state"] == "held" and status["instrument"] == "device"
    remote.release("device")
    status = flex_status("test_release.Device", address)
    assert status["state"] == "released" and status["since"]
    assert flex_status("some.Other", address)["state"] == "absent"
    assert flex_status("test_release.Device", "tcp://127.0.0.1:1", timeout=0.3)["state"] == "off"
