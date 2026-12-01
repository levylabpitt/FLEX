"""Experiment runner tests: real subprocesses against a real station server."""

import time
from pathlib import Path

import pytest

from flex.instrument import Numbers, SimulatedInstrument
from flex.protocols.zmq import ZMQInstrumentError
from flex.runner import RunClient, RunServer
from flex.server import StationServer
from flex.station import Station


@pytest.fixture
def stack(tmp_path):
    sim = SimulatedInstrument("bench")
    sim.add_sim_parameter("gate", unit="V", vals=Numbers(-5, 5))
    sim.add_sim_parameter("heater", unit="W")
    sim.apply_safe({"heater": 0})
    station = Station({"bench": sim}, name="teststation")
    stations = StationServer(station)
    stations.start()
    runner = RunServer(f"tcp://127.0.0.1:{stations.port}", root=tmp_path / "runs", abort_grace=5)
    runner.start()
    client = RunClient(f"tcp://127.0.0.1:{runner.port}", timeout=3.0)
    yield station, runner, client, tmp_path
    client.close()
    runner.stop()
    stations.stop()
    station.close()


def test_run_finishes_with_result_and_log(stack):
    station, _, client, _ = stack
    rec = client.submit(
        "def run(station, level=0):\n"
        "    station.bench.gate(level)\n"
        "    print('gate set')\n"
        "    return {'gate': station.bench.gate()}\n",
        params={"level": 1.5}, name="setgate",
    )
    done = client.wait(rec["id"])
    assert done["status"] == "done"
    assert done["result"] == {"gate": 1.5}
    assert done["params"] == {"level": 1.5}
    assert "gate set" in done["log"]
    assert station.bench.values["gate"] == 1.5


def test_failed_run_keeps_the_error_and_traceback(stack):
    _, _, client, _ = stack
    rec = client.submit("def run(station):\n    raise ValueError('boom')\n")
    done = client.wait(rec["id"])
    assert done["status"] == "failed"
    assert done["error"] == "ValueError: boom"
    assert any("Traceback" in line for line in done["log"])


def test_missing_entry_function_fails_clearly(stack):
    _, _, client, _ = stack
    done = client.wait(client.submit("x = 1\n")["id"])
    assert done["status"] == "failed"
    assert "no function 'run'" in done["error"]


def test_syntax_error_is_rejected_at_submit(stack):
    _, _, client, _ = stack
    with pytest.raises(ZMQInstrumentError, match="submitted script"):
        client.submit("def run(station:\n")
    assert client.runs() == []


LONG = (
    "import time\n"
    "def run(station):\n"
    "    print('started', flush=True)\n"
    "    try:\n"
    "        while True:\n"
    "            time.sleep(0.1)\n"
    "    finally:\n"
    "        station.bench.gate(0)\n"
    "        print('cleaned up', flush=True)\n"
)


def _wait_for_line(client, run_id, text, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if text in client.run(run_id)["log"]:
            return
        time.sleep(0.1)
    raise AssertionError(f"'{text}' never appeared in the log")


def test_one_run_at_a_time(stack):
    _, _, client, _ = stack
    first = client.submit(LONG)
    _wait_for_line(client, first["id"], "started")
    with pytest.raises(ZMQInstrumentError, match="Busy"):
        client.submit("def run(station): pass\n")
    client.abort()
    client.wait(first["id"])


def test_abort_runs_the_scripts_cleanup(stack):
    station, _, client, _ = stack
    station.bench.parameters["gate"].set(2.0)
    rec = client.submit(LONG)
    _wait_for_line(client, rec["id"], "started")
    client.abort(rec["id"])
    done = client.wait(rec["id"])
    assert done["status"] == "aborted"
    assert "cleaned up" in done["log"]
    assert station.bench.values["gate"] == 0  # the finally block ran


def test_abort_cuts_a_long_sleep_short(stack):
    _, _, client, _ = stack
    script = (
        "import time\n"
        "def run(station):\n"
        "    try:\n"
        "        print('waiting', flush=True)\n"
        "        time.sleep(120)\n"
        "    finally:\n"
        "        print('cleaned up', flush=True)\n"
    )
    rec = client.submit(script)
    _wait_for_line(client, rec["id"], "waiting")
    began = time.monotonic()
    client.abort(rec["id"])
    done = client.wait(rec["id"])
    assert done["status"] == "aborted" and "cleaned up" in done["log"]
    assert time.monotonic() - began < 8  # well inside the 10 s kill deadline


def test_events_stream_status_and_log(stack):
    _, runner, client, _ = stack
    events = []
    sub = client.subscribe(events.append)
    time.sleep(0.3)  # let the SUB socket connect
    rec = client.submit("def run(station):\n    print('hello')\n")
    client.wait(rec["id"])
    time.sleep(0.3)
    sub.stop()
    assert ("run.log", "hello") in [(e["event"], e.get("line")) for e in events]
    assert [e["status"] for e in events if e["event"] == "run.status"] == ["running", "done"]
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(seqs)


def test_run_records_survive_and_stale_runs_are_marked_interrupted(tmp_path):
    first = RunServer("tcp://127.0.0.1:1", root=tmp_path / "runs")
    first._db.execute("INSERT INTO runs (id, status, params, started) VALUES ('old', 'running', '{}', 0)")
    first._db.commit()
    first.stop()
    second = RunServer("tcp://127.0.0.1:1", root=tmp_path / "runs")
    try:
        assert second._record("old")["status"] == "interrupted"
    finally:
        second.stop()


def test_token_guards_every_call_but_ack(tmp_path):
    runner = RunServer("tcp://127.0.0.1:1", root=tmp_path / "runs", token="s3cret")
    runner.start()
    address = f"tcp://127.0.0.1:{runner.port}"
    try:
        with RunClient(address, timeout=3.0) as anonymous:  # connecting (ACK) needs no token
            with pytest.raises(ZMQInstrumentError, match="Unauthorized"):
                anonymous.runs()
            with pytest.raises(ZMQInstrumentError, match="Unauthorized"):
                anonymous.submit("def run(station): pass\n")
        with RunClient(address, timeout=3.0, token="s3cret") as client:
            assert client.runs() == []
    finally:
        runner.stop()


def test_stopping_the_runner_aborts_a_run_with_its_cleanup(stack):
    station, runner, client, _ = stack
    station.bench.parameters["gate"].set(2.0)
    rec = client.submit(LONG)
    _wait_for_line(client, rec["id"], "started")
    runner.stop()  # the station is still up, so the script's finally block can reach it
    assert station.bench.values["gate"] == 0
    assert "cleaned up" in (Path(rec["dir"]) / "run.log").read_text()


def test_a_run_holds_the_station_until_it_ends(stack):
    from flex.client import connect

    station, runner, client, _ = stack
    station.bench.parameters["gate"].set(2.0)
    rec = client.submit(LONG)
    _wait_for_line(client, rec["id"], "started")
    with connect(runner.station, timeout=3.0) as other:
        assert other.bench.gate() == 2.0  # reads pass
        with pytest.raises(ZMQInstrumentError, match=f"in use by {rec['id']}"):
            other.bench.gate(1.0)
        client.abort(rec["id"])
        client.wait(rec["id"])  # the script's own cleanup wrote through its lease
        assert other.bench.gate() == 0
        other.bench.gate(1.0)  # and the station is free again


def test_submit_is_refused_while_someone_else_holds_the_station(stack):
    from flex.protocols.zmq import ZMQInstrument

    _, runner, client, _ = stack
    with ZMQInstrument("other", runner.station, timeout=3.0) as other:
        other.call("leaseAcquire", {"holder": "someone", "token": "x", "ttl": 30})
        with pytest.raises(ZMQInstrumentError, match="Cannot start.*in use by someone"):
            client.submit("def run(station): pass\n")
        assert client.runs() == []
        other.call("leaseRelease", {"token": "x"})
    assert client.wait(client.submit("def run(station): pass\n")["id"])["status"] == "done"


def _wait_until(condition, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


HEAT = "def run(station, fail=False):\n    station.bench.heater(5)\n    if fail:\n        raise RuntimeError('boom')\n"


def test_a_clean_run_leaves_the_station_as_the_script_left_it(stack):
    station, _, client, _ = stack
    assert client.wait(client.submit(HEAT)["id"])["status"] == "done"
    time.sleep(0.5)
    assert station.bench.values["heater"] == 5


def test_a_failed_run_puts_the_station_in_its_safe_state(stack):
    station, _, client, _ = stack
    assert client.wait(client.submit(HEAT, params={"fail": True})["id"])["status"] == "failed"
    assert _wait_until(lambda: station.bench.values["heater"] == 0)


def test_an_aborted_run_puts_the_station_in_its_safe_state(stack):
    station, _, client, _ = stack
    rec = client.submit("import time\ndef run(station):\n    station.bench.heater(5)\n"
                        "    print('started', flush=True)\n    time.sleep(60)\n")
    _wait_for_line(client, rec["id"], "started")
    client.abort(rec["id"])
    assert client.wait(rec["id"])["status"] == "aborted"
    assert _wait_until(lambda: station.bench.values["heater"] == 0)


def test_a_run_records_the_experiments_it_started(stack):
    _, _, client, _ = stack
    script = ("from flex.runner import note_experiment\n"
              "def run(station):\n    return [note_experiment('exp-1'), note_experiment('exp-2')]\n")
    done = client.wait(client.submit(script)["id"])
    assert done["status"] == "done"
    assert done["experiments"] == ["exp-1", "exp-2"]
    assert done["result"] == [done["id"], done["id"]]


def test_note_experiment_is_a_no_op_outside_a_run(monkeypatch):
    from flex.runner import RUN_DIR_ENV, RUN_ID_ENV, note_experiment

    monkeypatch.delenv(RUN_ID_ENV, raising=False)
    monkeypatch.delenv(RUN_DIR_ENV, raising=False)
    assert note_experiment("exp-1") is None


def test_one_token_opens_both_the_station_and_the_runner(tmp_path):
    sim = SimulatedInstrument("bench")
    sim.add_sim_parameter("gate", unit="V")
    station = Station({"bench": sim}, name="teststation")
    stations = StationServer(station, token="s3cret")
    stations.start()
    runner = RunServer(f"tcp://127.0.0.1:{stations.port}", root=tmp_path / "runs", token="s3cret")
    runner.start()
    try:
        with RunClient(f"tcp://127.0.0.1:{runner.port}", timeout=3.0, token="s3cret") as client:
            done = client.wait(client.submit("def run(station):\n    station.bench.gate(1.5)\n")["id"])
        assert done["status"] == "done", done
        assert sim.values["gate"] == 1.5
    finally:
        runner.stop()
        stations.stop()
        station.close()


# -- approval --------------------------------------------------------------------


@pytest.fixture
def gated(tmp_path):
    """A runner on which runs submitted by an AI agent ("mcp") wait for approval."""
    sim = SimulatedInstrument("bench")
    sim.add_sim_parameter("gate", unit="V")
    station = Station({"bench": sim}, name="teststation")
    stations = StationServer(station)
    stations.start()
    runner = RunServer(f"tcp://127.0.0.1:{stations.port}", root=tmp_path / "runs", approval=["mcp"])
    runner.start()
    client = RunClient(f"tcp://127.0.0.1:{runner.port}", timeout=3.0)
    yield sim, runner, client
    client.close()
    runner.stop()
    stations.stop()
    station.close()


SET_GATE = "def run(station, level=1.0):\n    station.bench.gate(level)\n    return {'gate': level}\n"


def test_a_run_that_needs_approval_does_not_start_by_being_submitted(gated):
    sim, runner, client = gated
    rec = client.submit(SET_GATE, params={"level": 2.0}, name="set gate", origin="mcp")
    assert rec["status"] == "pending" and rec["origin"] == "mcp"
    time.sleep(0.6)
    assert sim.values["gate"] == 0.0 and runner.active() is None and runner.pending() == 1
    waiting = client.run(rec["id"])
    assert waiting["status"] == "pending" and waiting["script"] == SET_GATE  # what is to be approved
    assert waiting["params"] == {"level": 2.0}

    assert client.approve(rec["id"])["status"] == "running"
    done = client.wait(rec["id"])
    assert done["status"] == "done" and done["result"] == {"gate": 2.0}
    assert sim.values["gate"] == 2.0 and runner.pending() == 0


def test_a_rejected_run_never_starts(gated):
    sim, _, client = gated
    rec = client.submit(SET_GATE, origin="mcp")
    rejected = client.reject(rec["id"], "voltage too high for this sample")
    assert rejected["status"] == "rejected" and rejected["error"] == "voltage too high for this sample"
    assert client.wait(rec["id"])["status"] == "rejected"  # terminal: a waiting client is released
    assert sim.values["gate"] == 0.0
    for decide in (client.approve, client.reject):  # decided once
        with pytest.raises(ZMQInstrumentError, match="not waiting for approval"):
            decide(rec["id"])


def test_other_origins_start_at_once_and_only_waiting_runs_can_be_approved(gated):
    _, _, client = gated
    rec = client.submit(SET_GATE, origin="cli")
    assert rec["status"] == "running"
    assert client.wait(rec["id"])["status"] == "done"
    with pytest.raises(ZMQInstrumentError, match="is done, not waiting"):
        client.approve(rec["id"])


def test_a_waiting_run_does_not_block_others_and_is_refused_while_one_runs(gated):
    _, _, client = gated
    waiting = client.submit(SET_GATE, origin="mcp")
    busy = client.submit(LONG.replace("station.bench.gate(0)", "pass"))  # a person's run goes ahead
    _wait_for_line(client, busy["id"], "started")
    with pytest.raises(ZMQInstrumentError, match="Busy"):
        client.approve(waiting["id"])
    assert client.run(waiting["id"])["status"] == "pending"  # still there to approve afterwards
    client.abort()
    client.wait(busy["id"])
    assert client.wait(client.approve(waiting["id"])["id"])["status"] == "done"


def test_waiting_runs_survive_a_restart(tmp_path):
    first = RunServer("tcp://127.0.0.1:1", root=tmp_path / "runs", approval=["mcp"])
    first.start()
    with RunClient(f"tcp://127.0.0.1:{first.port}", timeout=3.0) as client:
        rec = client.submit(SET_GATE, origin="mcp")
    first.stop()
    second = RunServer("tcp://127.0.0.1:1", root=tmp_path / "runs", approval=["mcp"])
    try:
        assert second._record(rec["id"])["status"] == "pending" and second.pending() == 1
    finally:
        second.stop()


def test_a_run_loads_the_configuration_of_the_flex_that_runs_it(tmp_path, monkeypatch):
    """`flex serve --config x.toml`: an Experiment inside a run records where x.toml says."""
    config = tmp_path / "x.toml"
    config.write_text("[lab]\nstation = \"from-x\"\n", encoding="utf-8")
    monkeypatch.delenv("FLEX_CONFIG", raising=False)
    station = Station({"bench": SimulatedInstrument("bench")}, name="teststation")
    stations = StationServer(station)
    stations.start()
    runner = RunServer(f"tcp://127.0.0.1:{stations.port}", root=tmp_path / "runs", config=config)
    runner.start()
    try:
        with RunClient(f"tcp://127.0.0.1:{runner.port}", timeout=3.0) as client:
            script = ("from flex.config import load_config\n"
                      "def run(station):\n    return load_config().lab.station\n")
            assert client.wait(client.submit(script)["id"])["result"] == "from-x"
    finally:
        runner.stop()
        stations.stop()
        station.close()
