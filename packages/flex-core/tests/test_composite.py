"""Composite instruments: built from other instruments of the station, which they own."""

import threading
import time

import pytest

from flex.client import connect
from flex.config import FlexConfig
from flex.instrument import Instrument, Numbers, SimulatedInstrument, read
from flex.protocols import ZMQInstrumentError
from flex.server import StationServer
from flex.station import Station


class Lamp(SimulatedInstrument):
    def __init__(self, name="lamp"):
        super().__init__(name)
        self.power = self.add_sim_parameter("power", unit="W", vals=Numbers(0, 10))
        self.busy = threading.Lock()  # held while the lamp is being commanded
        self.overlaps = 0

    def set_power(self, watts: float) -> None:
        if not self.busy.acquire(blocking=False):
            self.overlaps += 1  # two threads at once: what sharing a worker prevents
            return
        try:
            time.sleep(0.01)
            self.power(watts)
        finally:
            self.busy.release()

    @read
    def level(self) -> float:
        return self.values["power"]

    def safe(self) -> None:
        self.values["power"] = 0.0
        self.values.setdefault("order", []).append(self.name)


class Meter(SimulatedInstrument):
    def __init__(self, name="meter"):
        super().__init__(name)
        self.add_sim_parameter("reading", initial=1.0)

    def safe(self) -> None:
        self.values.setdefault("order", []).append(self.name)


class Bench(Instrument):
    """A composite: a lamp and a meter used together."""

    uses = {"lamp": Lamp, "meter": Meter}

    def __init__(self, name="bench", *, lamp, meter, gain: float = 1.0):
        super().__init__(name)
        self.lamp, self.meter, self.gain = lamp, meter, gain
        self.use(lamp=lamp, meter=meter)
        self.safe_calls: list[str] = []

    def illuminate(self, watts: float) -> float:
        """Set the lamp and read the meter, as one step."""
        self.lamp.set_power(watts)
        return self.meter.values["reading"] * watts * self.gain

    def safe(self) -> None:
        self.safe_calls.append(f"bench saw lamp at {self.lamp.values['power']}")

    @classmethod
    def simulated(cls, name, **options):
        return cls(name, lamp=Lamp("sim-lamp"), meter=Meter("sim-meter"), **options)


CONFIG = {
    "instruments": {
        "bench": {"driver": "test_composite:Bench", "uses": {"lamp": "lamp", "meter": "meter"},
                  "gain": 2.0},
        "lamp": {"driver": "test_composite:Lamp"},
        "meter": {"driver": "test_composite:Meter"},
    }
}


def test_parts_are_built_first_and_passed_in():
    station = Station.load(FlexConfig.model_validate(CONFIG))
    try:
        assert station.failed == {}
        bench = station.bench
        assert bench.lamp is station.lamp and bench.meter is station.meter and bench.gain == 2.0
        assert station.owners == {"lamp": "bench", "meter": "bench"}
        assert station.order() == ["bench", "lamp", "meter"]
        assert bench.illuminate(3.0) == 6.0
    finally:
        station.close()


def test_a_composite_fails_with_its_part_and_says_which():
    config = {"instruments": {
        **CONFIG["instruments"],
        "lamp": {"driver": "test_composite:Nope"},
    }}
    station = Station.load(FlexConfig.model_validate(config))
    try:
        assert set(station.failed) == {"lamp", "bench"}
        assert "its lamp 'lamp' failed to load" in station.failed["bench"]
        assert "meter" in station.instruments
    finally:
        station.close()


@pytest.mark.parametrize("uses, message", [
    ({"lamp": "lamp", "meter": "ghost"}, "'ghost' is not an instrument"),
    ({"lamp": "lamp"}, "missing meter"),
    ({"lamp": "meter", "meter": "meter"}, "must be a Lamp"),
])
def test_wrong_parts_are_refused(uses, message):
    config = {"instruments": {**CONFIG["instruments"], "bench": {"driver": "test_composite:Bench", "uses": uses}}}
    station = Station.load(FlexConfig.model_validate(config))
    try:
        assert message in station.failed["bench"]
    finally:
        station.close()


def test_a_part_belongs_to_one_composite():
    config = {"instruments": {
        **CONFIG["instruments"],
        "second": {"driver": "test_composite:Bench", "uses": {"lamp": "lamp", "meter": "meter"}},
    }}
    station = Station.load(FlexConfig.model_validate(config))
    try:
        assert "already part of 'bench'" in station.failed["second"]
    finally:
        station.close()


def test_a_simulated_composite_builds_its_own_parts():
    config = {"instruments": {"bench": {"driver": "test_composite:Bench", "simulate": True,
                                        "uses": {"lamp": "lamp", "meter": "meter"}, "gain": 3.0}}}
    station = Station.load(FlexConfig.model_validate(config))
    try:
        assert station.failed == {} and list(station.instruments) == ["bench"]
        assert station.bench.illuminate(1.0) == 3.0 and station.owners == {}
    finally:
        station.close()


def test_a_driver_without_its_own_simulation_gets_the_generic_one():
    station = Station.load(FlexConfig.model_validate(
        {"instruments": {"meter": {"driver": "test_composite:Meter", "simulate": True}}}))
    try:
        assert type(station.meter) is SimulatedInstrument
    finally:
        station.close()


def test_safe_state_runs_the_composite_first():
    station = Station.load(FlexConfig.model_validate(CONFIG))
    try:
        station.lamp.values["power"] = 5.0
        station.safe()
        assert station.bench.safe_calls == ["bench saw lamp at 5.0"]  # before the lamp went off
        assert station.lamp.values["order"] == ["lamp"] and station.lamp.values["power"] == 0.0
    finally:
        station.close()


# -- through the station server ---------------------------------------------------


@pytest.fixture
def served():
    station = Station.load(FlexConfig.model_validate(CONFIG))
    server = StationServer(station)
    server.start()
    remote = connect(f"tcp://127.0.0.1:{server.port}", timeout=3.0)
    yield station, server, remote
    remote.close()
    server.stop()
    station.close()


def test_a_part_can_be_read_but_only_changed_through_its_composite(served):
    from flex.protocols import ZMQInstrumentError

    station, _, remote = served
    assert remote.lamp.level() == 0.0 and remote.lamp.power() == 0.0  # reads are open
    with pytest.raises(ZMQInstrumentError, match="lamp is part of bench: change it through bench"):
        remote.lamp.set_power(4.0)
    with pytest.raises(ZMQInstrumentError, match="part of bench"):
        remote.lamp.power(4.0)
    assert remote.bench.illuminate(4.0) == 8.0
    assert station.lamp.values["power"] == 4.0


def test_describe_shows_what_is_built_from_what(served):
    _, _, remote = served
    info = remote.describe()["instruments"]
    assert info["bench"]["uses"] == {"lamp": "lamp", "meter": "meter"} and info["bench"]["part_of"] is None
    assert info["lamp"]["part_of"] == "bench" and info["lamp"]["uses"] == {}


def test_a_composite_and_its_parts_never_run_two_commands_at_once(served):
    station, server, remote = served
    assert server._workers["lamp"] is server._workers["bench"] is server._workers["meter"]
    address = f"tcp://127.0.0.1:{server.port}"

    def drive():
        with connect(address, timeout=5.0) as client:
            for _ in range(15):
                client.bench.illuminate(2.0)

    def watch():
        with connect(address, timeout=5.0) as client:
            for _ in range(30):
                client.lamp.level()

    threads = [threading.Thread(target=drive), threading.Thread(target=drive), threading.Thread(target=watch)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert station.lamp.overlaps == 0


def test_making_one_composite_safe_includes_its_parts_in_order(served):
    station, _, remote = served
    station.lamp.values["power"] = 6.0
    remote.bench.make_safe()
    deadline = time.monotonic() + 5
    while "order" not in station.meter.values and time.monotonic() < deadline:  # the last in the queue
        time.sleep(0.05)
    assert station.bench.safe_calls == ["bench saw lamp at 6.0"]
    assert station.lamp.values["power"] == 0.0 and station.meter.values["order"] == ["meter"]


def test_a_composite_can_be_written_while_a_run_holds_it(served):
    station, server, remote = served
    remote._link.call("leaseAcquire", {"holder": "run-1", "token": "t1", "ttl": 30})
    with pytest.raises(ZMQInstrumentError, match="in use by run-1"):
        remote.bench.illuminate(1.0)
    with connect(f"tcp://127.0.0.1:{server.port}", timeout=3.0) as owner:
        owner._auth["lease"] = "t1"
        assert owner.bench.illuminate(1.0) == 2.0
