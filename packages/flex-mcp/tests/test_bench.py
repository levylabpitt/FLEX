"""What an AI agent can and cannot do, against a real station and runner."""

import asyncio
import json
import sys
import time

import pytest

from flex.config import FlexConfig
from flex.instrument import Numbers, SimulatedInstrument, limits, read
from flex.runner import RunClient, RunServer
from flex.server import StationServer
from flex.station import Station
from flex_mcp.bench import CLIENT, Bench


class Source(SimulatedInstrument):
    def __init__(self, name="source"):
        super().__init__(name)
        self.voltage = self.add_sim_parameter("voltage", unit="V", vals=Numbers(-2, 2))
        self.add_parameter("trace", getter=lambda: [0.5] * 5000, doc="A long detector trace")

    @limits(amps=(0, 0.1))
    def set_compliance(self, amps: float) -> None:
        """Set the current compliance."""
        self.values["compliance"] = amps

    @read
    def measure(self, average: int = 1) -> float:
        """The present current."""
        return 0.125 * average

    def safe(self) -> None:
        self.voltage(0.0)


@pytest.fixture
def bench(tmp_path):
    source = Source()
    station = Station({"source": source}, name="teststation")
    stations = StationServer(station)
    stations.start()
    path = tmp_path / "flex.toml"
    path.write_text("[data]\n" + f'root = "{tmp_path.as_posix()}"\n', encoding="utf-8")
    runner = RunServer(f"tcp://127.0.0.1:{stations.port}", root=tmp_path / "runs", approval=["mcp"],
                       config=path)
    runner.start()
    path.write_text(path.read_text(encoding="utf-8")
                    + f"[server]\nport = {stations.port}\n[runner]\nport = {runner.port}\n", encoding="utf-8")
    yield Bench(path), source, RunClient(f"tcp://127.0.0.1:{runner.port}", timeout=3.0), tmp_path
    runner.stop()
    stations.stop()
    station.close()


SWEEP = """\
from flex import Experiment

def run(station, stop=1.0, points=3):
    source = station.source
    volts = []
    with Experiment("agent", name="sweep", cell_log=False, notify=False) as exp:
        exp.add_instrument(source)
        try:
            with exp.measurement("sweep") as m:
                for i in range(points):
                    v = stop * i / (points - 1)
                    source.voltage(v)
                    m.add_row(voltage=v, current=source.measure())
                    volts.append(v)
                    print(f"{v:.2f} V", flush=True)
        finally:
            source.voltage(0)
    return {"voltage": volts}
"""


def test_the_station_is_described_with_units_limits_and_what_changes_it(bench):
    agent, *_ = bench
    seen = agent.describe()
    assert seen["station"] == "teststation" and seen["runs_need_approval"] is True
    source = seen["instruments"]["source"]
    assert source["parameters"]["voltage"] == {
        "unit": "V", "readable": True, "settable": True, "limits": {"min": -2, "max": 2},
        "last_value": None, "about": ""}
    assert source["operations"]["set_compliance"]["changes_the_instrument"] is True
    assert source["operations"]["set_compliance"]["limits"] == {"amps": {"min": 0, "max": 0.1}}
    assert source["operations"]["measure"]["changes_the_instrument"] is False
    json.dumps(seen)  # everything a tool returns has to be plain data


def test_reading_is_free_and_long_arrays_come_back_as_a_summary(bench):
    agent, source, *_ = bench
    source.voltage(1.5)
    assert agent.read("source", "voltage") == {"value": 1.5, "unit": "V"}
    assert agent.call_read("source", "measure", kwargs={"average": 4}) == 0.5
    trace = agent.read("source", "trace")["value"]
    assert trace["array_of"] == 5000 and trace["min"] == trace["max"] == 0.5 and len(trace["first"]) == 20
    with pytest.raises(KeyError, match="has no parameter 'volts'"):
        agent.read("source", "volts")
    with pytest.raises(KeyError, match="No instrument 'lockin'"):
        agent.read("lockin", "x")


def test_an_agent_cannot_change_an_instrument_except_through_a_run(bench):
    agent, source, *_ = bench
    with pytest.raises(PermissionError, match="changes the instrument"):
        agent.call_read("source", "set_compliance", [0.05])
    assert "compliance" not in source.values
    for name in ("set", "set_parameter", "write", "call", "approve", "approve_run"):
        assert not hasattr(agent, name)  # there is no such door


def test_a_run_waits_for_a_person_then_runs_and_is_recorded(bench):
    agent, source, human, _ = bench
    submitted = agent.submit(SWEEP, {"stop": 1.0, "points": 3}, "sweep to 1 V")
    assert submitted["status"] == "pending" and "approve" in submitted["what_now"]
    assert agent.wait(submitted["id"], timeout=0.6)["status"] == "pending"
    assert source.values["voltage"] == 0.0  # nothing has happened

    human.approve(submitted["id"])  # the person, in the dashboard
    done = agent.wait(submitted["id"], timeout=30)
    assert done["status"] == "done", done
    assert done["result"] == {"voltage": [0.0, 0.5, 1.0]} and "1.00 V" in done["log"]
    assert source.values["voltage"] == 0.0  # its own cleanup ran

    (experiment_id,) = done["experiments"]
    recorded = agent.experiment(experiment_id)
    assert recorded["name"] == "sweep" and recorded["measurements"][0]["rows"] == 3
    assert recorded["measurements"][0]["file"]["uri"].endswith(".h5")
    assert agent.experiments(5)[0]["id"] == experiment_id
    assert agent.runs(5)[0]["id"] == submitted["id"]
    json.dumps([done, recorded])


def test_a_rejected_run_tells_the_agent_so(bench):
    agent, source, human, _ = bench
    submitted = agent.submit(SWEEP, name="sweep")
    human.reject(submitted["id"], "wrong sample mounted")
    ended = agent.wait(submitted["id"], timeout=5)
    assert ended["status"] == "rejected" and ended["error"] == "wrong sample mounted"
    assert "did not run" in ended["what_now"]


def test_a_value_outside_a_limit_fails_the_run_and_the_station_is_made_safe(bench):
    agent, source, human, _ = bench
    script = "def run(station):\n    station.source.voltage(1.0)\n    station.source.voltage(5.0)\n"
    submitted = agent.submit(script, name="too far")
    human.approve(submitted["id"])
    failed = agent.wait(submitted["id"], timeout=30)
    assert failed["status"] == "failed" and "outside [-2, 2]" in failed["error"]
    deadline = time.monotonic() + 5
    while source.values["voltage"] != 0.0 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert source.values["voltage"] == 0.0  # the station's safe state, not the script's doing


def test_make_safe_and_how_the_agent_is_listed(bench):
    agent, source, *_ = bench
    source.voltage(1.5)
    assert agent.safe() == {"safe_state_requested_for": ["source"]}
    deadline = time.monotonic() + 5
    while source.values["voltage"] != 0.0 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert source.values["voltage"] == 0.0
    with agent._station() as station:
        assert CLIENT in {c["client"] for c in station.describe()["clients"]}


def test_a_station_that_is_not_running_is_explained(tmp_path):
    agent = Bench(FlexConfig.model_validate({"server": {"port": 1}, "runner": {"port": 2}}))
    agent._station.__wrapped__  # noqa: B018 - the context managers exist
    with pytest.raises(RuntimeError, match="FLEX has to be running"):
        agent.describe()


def test_the_guide_is_the_skill_without_its_front_matter():
    text = Bench.guide()
    assert text.startswith("# Writing a FLEX run") and "def run(station" in text
    assert "name: flex-run" not in text


def test_over_the_mcp_protocol(bench):
    """The real server process, driven by an MCP client over stdio."""
    from mcp import Client, StdioServerParameters

    agent, source, human, tmp_path = bench
    config = tmp_path / "flex.toml"

    def data(result):
        assert not result.is_error, result.content
        return json.loads(result.content[0].text)

    async def session():
        server = StdioServerParameters(command=sys.executable,
                                       args=["-m", "flex_mcp", "--config", str(config)])
        async with Client(server) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            assert {"station", "guide", "submit_run", "wait_for_run", "make_safe"} <= tools
            assert not {t for t in tools if "approve" in t or "set_" in t}
            assert "source" in data(await client.call_tool("station", {}))["instruments"]
            run = data(await client.call_tool("submit_run", {
                "script": "def run(station):\n    station.source.voltage(1.0)\n    return {'ok': True}\n",
                "name": "set 1 V"}))
            assert run["status"] == "pending"
            human.approve(run["id"])
            ended = data(await client.call_tool("wait_for_run", {"run_id": run["id"], "timeout_seconds": 30}))
            assert ended["status"] == "done" and ended["result"] == {"ok": True}
            refused = await client.call_tool("read_operation", {
                "instrument": "source", "operation": "set_compliance", "args": [0.05]})
            assert refused.is_error and "changes the instrument" in refused.content[0].text
            missing = await client.call_tool("read_parameter", {"instrument": "lockin", "parameter": "x"})
            assert missing.is_error and "No instrument 'lockin'" in missing.content[0].text

    asyncio.run(session())
    assert source.values["voltage"] == 1.0


def test_an_agent_shapes_a_pulse_from_a_description(tmp_path):
    """The whole path: describe the station, submit a run that filters, a person approves,
    the result comes back with the measured transmission."""
    pytest.importorskip("flex_pulse_shaper")
    from flex_pulse_shaper import paths

    config = tmp_path / "flex.toml"
    config.write_text("[data]\n" + f'root = "{tmp_path.as_posix()}"\n'
                      "[lab]\nstation = \"optics\"\n"
                      "[instruments.shaper]\ndriver = \"flex_pulse_shaper.instrument:PulseShaper\"\nsimulate = true\n", encoding="utf-8")
    paths.root.cache_clear()
    paths.calibration_dir.cache_clear()
    station = Station.load(config)
    stations = StationServer(station)
    stations.start()
    runner = RunServer(f"tcp://127.0.0.1:{stations.port}", root=tmp_path / "runs", approval=["mcp"], config=config)
    runner.start()
    config.write_text(config.read_text(encoding="utf-8")
                      + f"[server]\nport = {stations.port}\n[runner]\nport = {runner.port}\n", encoding="utf-8")
    try:
        agent = Bench(config)
        assert "coverage" in agent.describe()["instruments"]["shaper"]["operations"]
        coverage = agent.call_read("shaper", "coverage")
        assert coverage["light_nm"][0] < 760 < coverage["light_nm"][1]
        script = ("from flex_pulse_shaper.procedures import apply_and_verify\n\n"
                  "def run(station, cut_nm=760.0):\n"
                  "    return apply_and_verify(station.shaper, [400, cut_nm - 0.1, cut_nm, 1200], [0, 0, 1, 1])\n")
        submitted = agent.submit(script, {"cut_nm": 760.0}, "filter below 760 nm")
        with RunClient(f"tcp://127.0.0.1:{runner.port}", timeout=5.0) as person:
            person.approve(submitted["id"])
        done = agent.wait(submitted["id"], timeout=120)
        assert done["status"] == "done", done
        assert done["result"]["rms_error"] < 0.06
    finally:
        runner.stop()
        stations.stop()
        station.close()
        paths.root.cache_clear()
        paths.calibration_dir.cache_clear()
