"""Limits, read/write marks and the safe state, on the instrument itself."""

import pytest

from flex.config import FlexConfig
from flex.instrument import Numbers, SimulatedInstrument, limits, read, write
from flex.instrument.rules import as_validator, is_read
from flex.station import Station, open_station


class Source(SimulatedInstrument):
    def __init__(self, name="source"):
        super().__init__(name)
        self.stopped = False
        self.voltage = self.add_sim_parameter("voltage", unit="V", vals=Numbers(-10, 10))
        self.add_sim_parameter("mode", initial="CV")

    @limits(amps=(0, 1), mode=("CV", "CC"))
    def output(self, amps: float, mode: str = "CV") -> float:
        self.values["amps"] = amps
        return amps

    def ramp(self, target: float, rate: float = 1.0) -> None:
        self.values["target"] = target

    @read
    def measure(self) -> float:
        return 0.5

    @write
    def get_and_clear_errors(self) -> list:
        return []

    def get_status(self) -> str:
        return "ok"

    def safe(self) -> None:
        self.stopped = True


def test_limit_specs():
    assert as_validator((0, 1)).describe() == {"min": 0, "max": 1}
    assert as_validator([None, 5]).describe() == {"min": None, "max": 5}
    assert as_validator(["a", "b"]).describe() == {"one_of": ["a", "b"]}
    assert as_validator({"one_of": [1, 2]}).describe() == {"one_of": [1, 2]}
    assert as_validator({"min": -1}).describe() == {"min": -1, "max": None}
    for bad in ((2, 1), [], "text", {"low": 1}):
        with pytest.raises(ValueError):
            as_validator(bad)


def test_a_driver_limit_stops_the_call_before_the_body_runs():
    source = Source()
    assert source.output(0.5) == 0.5
    with pytest.raises(ValueError, match=r"output\(amps=\.\.\.\): 2 is outside"):
        source.output(2)
    with pytest.raises(ValueError, match="not one of"):
        source.output(0.5, mode="XX")
    with pytest.raises(TypeError, match="expected a number"):
        source.output("0.5")
    assert source.values["amps"] == 0.5


def test_limits_on_an_argument_the_method_lacks_are_refused():
    with pytest.raises(ValueError, match="no argument volts"):
        limits(volts=(0, 1))(lambda self, amps: None)


def test_reads_and_writes():
    source = Source()
    assert is_read(source, "measure")  # marked
    assert is_read(source, "get_status") and is_read(source, "idn")  # by name
    assert not is_read(source, "get_and_clear_errors")  # marked, despite the name
    assert not is_read(source, "ramp") and not is_read(source, "output")


def test_methods_lists_operations_and_leaves_out_the_transport():
    listed = Source().methods()
    assert {"output", "ramp", "measure", "get_status", "idn"} <= set(listed)
    assert not {"write", "query", "close", "add_parameter", "make_safe", "apply_limits"} & set(listed)
    assert listed["output"]["limits"] == {"amps": {"min": 0, "max": 1}, "mode": {"one_of": ["CV", "CC"]}}
    assert listed["measure"]["read"] is True and listed["ramp"]["read"] is False


def test_station_limits_tighten_the_drivers():
    source = Source()
    source.apply_limits({"voltage": [-2, 2], "output.amps": [0, 0.1], "ramp.target": [0, 5]})
    source.voltage(1.5)
    with pytest.raises(ValueError):
        source.voltage(5)  # inside the driver's range, outside the station's
    with pytest.raises(ValueError):
        source.output(0.5)
    with pytest.raises(ValueError):
        source.ramp(6)
    source.ramp(4)
    assert source.parameters["voltage"].describe()["limits"] == {"min": -2, "max": 2}
    assert source.methods()["output"]["limits"]["amps"] == {"min": 0, "max": 0.1}
    assert source.methods()["output"]["limits"]["mode"] == {"one_of": ["CV", "CC"]}  # kept


def test_a_station_limit_cannot_widen_the_drivers():
    source = Source()
    source.apply_limits({"voltage": [-50, 50]})
    with pytest.raises(ValueError):
        source.voltage(20)
    assert source.parameters["voltage"].describe()["limits"] == {"min": -10, "max": 10}


@pytest.mark.parametrize("key", ["volts", "nosuch.amps", "output.volts", "voltage.value"])
def test_a_limit_that_names_nothing_is_an_error(key):
    with pytest.raises(ValueError):
        Source().apply_limits({key: [0, 1]})


def test_safe_state_applies_station_steps_then_the_drivers():
    source = Source()
    source.voltage(5)
    source.apply_safe({"voltage": 0, "ramp": [0, 0.1], "output": 0})
    source.make_safe()
    assert source.values["voltage"] == 0 and source.values["target"] == 0
    assert source.values["amps"] == 0 and source.stopped


def test_safe_state_attempts_every_step_and_reports_all_failures():
    source = Source()
    source.apply_safe({"voltage": 99, "ramp": [0]})  # the first step breaks its limit
    with pytest.raises(RuntimeError, match="voltage"):
        source.make_safe()
    assert source.values["target"] == 0 and source.stopped  # the rest still ran
    with pytest.raises(ValueError, match="nosuch"):
        source.apply_safe({"nosuch": 0})


def test_rules_in_the_configuration_are_applied_when_the_station_loads():
    config = FlexConfig.model_validate({"instruments": {
        "source": {"driver": "test_rules:Source",
                   "limits": {"voltage": [-1, 1]}, "safe": {"voltage": 0}},
        "typo": {"driver": "test_rules:Source", "limits": {"voltge": [-1, 1]}},
    }})
    station = Station.load(config)
    try:
        assert list(station.instruments) == ["source"]
        assert "voltge" in station.failed["typo"]  # not loaded without its limit
        with pytest.raises(ValueError):
            station.source.voltage(2)
        station.source.voltage(1)
        station.safe()
        assert station.source.values["voltage"] == 0
    finally:
        station.close()


def test_open_station_uses_the_running_server_and_builds_locally_otherwise():
    from flex.client import RemoteStation
    from flex.server import StationServer

    served = Station({"source": Source()}, name="served")
    server = StationServer(served)
    server.start()
    try:
        config = FlexConfig.model_validate({
            "server": {"port": server.port},
            "instruments": {"source": {"driver": "test_rules:Source"}},
        })
        with open_station(config) as station:
            assert isinstance(station, RemoteStation) and station.name == "served"
            station.source.output(0.25)
        assert served.source.values["amps"] == 0.25
    finally:
        server.stop()
        served.close()
    with open_station(config) as station:  # the server is gone
        assert isinstance(station, Station)
        assert station.source.output(0.25) == 0.25
