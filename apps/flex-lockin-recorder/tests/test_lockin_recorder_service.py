"""The recorder as an instrument, and served to FLEX."""

import json
import time
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np
import pytest
from conftest import until
from nptdms import TdmsFile

from flex.client import RemoteStation
from flex.config import FlexConfig
from flex.remote import RemoteApp
from flex.server import StationServer
from flex.station import Station
from flex_lockin_recorder import APP, connections, instrument, recorder, wiring
from flex_lockin_recorder import service as service_module
from flex_lockin_recorder.instrument import LockinRecorder, RecorderError
from flex_lockin_recorder.procedures import load, run_sweep, sweep, wait_for_sweep
from flex_lockin_recorder.service import Client, data_dir, serve
from flex_lockin_recorder.tdms import DataFile

RAMP = {"Enable?": True, "Channel": 1, "Start": 0, "End": 0.1, "Pattern": "Ramp /", "Table": []}
SWEEP = {"sweepTime": 1, "initialWaitTime": 0.1, "returnToStart": False, "sweepChannels": [RAMP]}


@pytest.fixture
def flex(server):
    """A FLEX station that lists the app: (its recorder as a run sees it, the station's client)."""
    app = RemoteApp("recorder", server.address)
    station = StationServer(Station({"recorder": app}, name="bench", config=FlexConfig()), token="", monitor={})
    station.start()
    client = RemoteStation(f"tcp://127.0.0.1:{station.port}", timeout=20)
    yield client
    client.close()
    station.stop()
    app.close()


def test_the_app_is_registered():
    assert APP["module"] == "flex_lockin_recorder" and APP["port"] == 29530
    assert (Path(instrument.__file__).parent / APP["guide"]).exists()


def test_flex_records_and_sweeps(flex, tmp_path):
    rec = flex.recorder
    rec.configure(folder=str(tmp_path / "data"), comments="from FLEX", interval=0.3)
    rec.set_values({"Insertion": 78, "Sample": "SA1"})
    rec.start_recording()
    path = sweep(rec, channel=1, start=0, end=0.1, sweep_time=1, wait=0.1)
    state = rec.get_state()
    assert state["recording"] and not state["sweep"]["running"]
    assert rec.recording() and rec.interval() == 0.3 and rec.rows() > 0
    rec.stop_recording()
    assert Path(path).parent == tmp_path / "data" / "Sweeps"
    properties, data = TdmsFile.read(path).properties, load(path)
    assert "from FLEX" in properties["Notes"] and "SA1" in properties["<ExptParams>"]
    np.testing.assert_allclose(data["AI1"], 2 * data["AO1"])
    assert set(data["Insertion"]) == {78}
    [log] = (tmp_path / "data").glob("*.tdms")
    assert np.diff(load(log)["Time"]).max() < 0.6
    rec.clear_values()


def test_a_run_holds_the_recorder_and_its_failure_stops_the_sweep(flex, server, service):
    window = Client(server.port)
    window.call("start_recording")
    flex.request("leaseAcquire", holder="run 7", token="t", ttl=30)
    until(server.lease)
    assert "run 7" in window.call("poll")["held"]
    for method, params in (("start_sweep", {}), ("stop_recording", {}), ("quit", {}), ("configure", {"interval": 2})):
        with pytest.raises(RecorderError, match="in use by run 7"):
            window.call(method, **params)
    flex._auth["lease"] = "t"
    flex.recorder.start_sweep({**SWEEP, "sweepTime": 60})
    assert window.call("get_state")["sweep"]["running"]
    time.sleep(1.5)
    flex.request("leaseRelease", token="t", safe=True)
    until(lambda: not service.get_state()["sweep"]["running"])
    state = window.call("get_state")
    assert state["sweep"]["stopped"] and state["sweep"]["path"] and state["recording"]
    until(lambda: not server.lease())
    window.call("stop_recording")
    window.close()


def test_the_window_is_told_who_called(flex, server):
    calls = []
    window = Client(server.port)
    window.connect()
    from flex.client import Subscription

    events = Subscription(window.events, calls.append, ("instrument.call",))
    time.sleep(0.3)
    flex.recorder.configure(comments="x")
    window.call("configure", comments="y")
    until(lambda: len(calls) == 2)
    events.stop()
    assert [c["client"] for c in calls] == ["FLEX station", window.client]
    window.close()


def test_sweeps_of_several_outputs_and_as_set(service, fake):
    run_sweep(service, {"sweepTime": 0.5, "initialWaitTime": 0, "sweepChannels": [
        {"Channel": 1, "Start": 0, "End": 0.1}, {"Channel": 2, "Start": 0, "End": 1, "Pattern": "Ramp /\\"}]})
    assert [(c["Channel"], c["End"], c["Pattern"]) for c in fake.config["sweepChannels"]] == [
        (1, 0.1, "Ramp /"), (2, 1, "Ramp /\\")]
    assert service.get_sweep_config() == fake.config
    service.set_sweep_config({**SWEEP, "initialWaitTime": 0})
    run_sweep(service, {"sweepTime": 0.4})
    assert fake.config == service.get_sweep_config() == {**SWEEP, "initialWaitTime": 0, "sweepTime": 0.4}
    run_sweep(service)
    config = {**SWEEP, "sweepTime": 0.5, "initialWaitTime": 0, "returnToStart": True}
    given = json.loads(json.dumps(config))
    run_sweep(service, config)
    assert fake.config == config == given


def test_a_sweep_is_stopped(service):
    service.start_recording()
    number = service.start_sweep({**SWEEP, "sweepTime": 60})
    time.sleep(1.5)
    service.stop_sweep()
    path = wait_for_sweep(service, number)
    assert TdmsFile.read(path).properties["Sweep-Stopped"] == "TRUE"
    state = service.get_state()
    assert state["sweep"]["stopped"] and state["recording"]
    with pytest.raises(RecorderError, match="no sweep is running"):
        service.stop_sweep()


def test_a_sweep_is_saved_when_the_recorder_closes(service, tmp_path):
    service.start_sweep({**SWEEP, "sweepTime": 60})
    time.sleep(1.5)
    service.close()
    [path] = (tmp_path / "log" / "Sweeps").glob("*.tdms")
    assert len(load(path)["AO1"]) > 10


def test_sweeps_stay_within_the_limits_of_the_lockin_in_flex(service, fake, tmp_path):
    with open(tmp_path / "flex.toml", "a", encoding="utf-8") as config:
        config.write(f'[instruments.lockin]\ndriver = "levylab.lockin"\naddress = "{fake.address}"\n'
                     '[instruments.lockin.limits]\n"set_ao_dc.value" = [-0.5, 0.5]\n')
    with pytest.raises(RecorderError, match="AO1: 0.6 is outside.*flex.toml"):
        service.sweep_output(1, 0, 0.6, 1)
    with pytest.raises(RecorderError, match="AO2.*flex.toml"):
        service.start_sweep({**SWEEP, "sweepChannels": [RAMP, {**RAMP, "Channel": 2, "Pattern": "Table",
                                                              "Table": [0, -0.7]}]})
    wait_for_sweep(service, service.sweep_output(1, 0, 0.5, 0.3, 0))


def test_wiring_is_checked(service):
    assert service.configure(wiring={"current": 2, "plus": 3})["wiring"] == {
        **wiring.NOT_WIRED, "current": 2, "plus": 3}
    with pytest.raises(ValueError, match="different inputs"):
        service.configure(wiring={"minus": 3})


def test_all_values_of_a_reply_from_one_reading(service, fake, monkeypatch):
    asked = []
    reply = fake.reply
    monkeypatch.setattr(fake, "reply", lambda m, p: (asked.append(m), reply(m, p))[1])
    service.add_instrument("PPMS", "any app", fake.address)
    until(lambda: service.get_instruments()[0]["ok"])
    service.add_columns("PPMS", "getMagnet", [{"name": n, "field": n} for n in ("field", "status", "finished")],
                        every=0.5)
    time.sleep(3)
    assert asked.count("getMagnet") <= 8  # not three times as many
    until(lambda: service.get_latest().get("status") == "Charging")
    assert service.get_latest()["finished"] == 0 and service.get_latest()["field"] == 0
    with pytest.raises(ValueError, match="already used"):
        service.add_columns("PPMS", "getMagnet", [{"name": "new", "field": "field"}, {"name": "status"}])
    assert len(service.get_columns()) == 3


def test_lockin_details(service):
    service.start_recording()
    until(lambda: service.get_state()["rows"] > 2 and "fs" in service.get_state()["lockin"])
    state = service.get_state()
    lockin = state["lockin"]
    assert (lockin["fs"], lockin["samples"], lockin["fs_out"]) == (130000, 10000, 33.557)
    assert lockin["message_rate"] == pytest.approx(13, abs=2) and state["samples_per_row"] >= 4
    assert lockin["references"][0]["tc"] == 0.3 and lockin["outputs"][1]["offset"] == 0.1
    service.stop_recording()
    assert service.get_state()["file_size"] > 1000


def test_columns_from_a_driver_an_app_and_a_flex_station(service, fake):
    station = StationServer(Station({"meter": _Meter("meter")}, name="bench", config=FlexConfig()), token="",
                            monitor={})
    station.start()
    try:
        service.add_instrument("PPMS", "levylab.ppms", fake.address)
        service.add_instrument("Any", "any app", fake.address)
        service.add_instrument("Meter", "FLEX station", f"tcp://127.0.0.1:{station.port}/meter")
        until(lambda: all(i["ok"] for i in service.get_instruments()))
        assert "get_temperature" in [f["name"] for f in service.get_functions("PPMS")]
        assert "set_temperature" not in [f["name"] for f in service.get_functions("PPMS")]
        assert "getMagnet" in [f["name"] for f in service.get_functions("Any")]
        assert {f["name"] for f in service.get_functions("Meter")} == {"get_power", "level"}
        assert service.read_function("Any", "getMagnet")["values"] == {"field": 0, "status": "Charging",
                                                                       "finished": False}
        for name, function in (("PPMS", "set_temperature"), ("Any", "setTemperature"), ("Meter", "zero")):
            with pytest.raises(ValueError, match="does not read"):
                service.read_function(name, function, [10])
        with pytest.raises(ValueError, match="no 'nothing'"):
            service.add_columns("Any", "getMagnet", [{"name": "T", "field": "nothing"}])

        service.add_columns("PPMS", "get_temperature", [{"name": "Temperature", "unit": "K"}], every=0.2)
        service.add_columns("Any", "getMagnet", [{"name": "B", "field": "field"}], every=0.2)
        service.add_columns("Meter", "get_power", [{"name": "Power"}], every=0.2)
        service.add_columns("Meter", "level", [{"name": "Level"}], every=0.2)
        service.start_recording()
        until(lambda: service.get_latest().get("Level") == 7 and service.get_latest().get("B") == 0
              and service.get_state()["rows"] > 4)
        path = service.get_state()["path"]
        service.stop_recording()
        data = load(path)
        assert [data[n][-1] for n in ("Temperature", "B", "Power", "Level")] == [4.2, 0, 3, 7]
        with pytest.raises(RecorderError, match="used by Temperature"):
            service.remove_instrument("PPMS")
        service.remove_column("Temperature")
        service.remove_instrument("PPMS")
        assert "PPMS" not in [i["name"] for i in service.get_instruments()]
    finally:
        station.stop()


class _Meter(instrument.Instrument):
    def __init__(self, name):
        super().__init__(name)
        self.add_parameter("level", getter=lambda: 7)

    def get_power(self):
        return 3

    def zero(self):
        pass


def test_every_driver_can_be_offered():
    found = connections.drivers()
    assert found["levylab.ppms"] == "tcp://localhost:29270" and "flex.remote" not in found
    assert all(isinstance(address, str) for address in found.values())


@pytest.fixture
def dscan_app(monkeypatch):
    """The d-scan app, as if installed, with its instrument served on another port."""
    from flex.appkit import AppServer

    server = AppServer("d-scan", {"dscan": _Meter("dscan")}, None)
    port = urlsplit(server.address).port
    monkeypatch.setattr(connections.components, "apps", lambda: {
        "dscan": {"title": "d-scan", "port": port}, "lockin-recorder": {"title": "Lock-in Recorder", "port": 29530}})
    for listing in (connections.apps, connections.drivers):
        listing.cache_clear()
    yield f"tcp://localhost:{port}"
    server.close()
    for listing in (connections.apps, connections.drivers):
        listing.cache_clear()


def test_a_flex_app_can_be_added_by_its_name(service, dscan_app):
    offered = service.get_drivers()
    assert offered["d-scan app"] == dscan_app
    assert "Lock-in Recorder app" not in offered and "sphere.dscan" not in offered
    service.add_instrument("d-scan", "d-scan app")
    service.add_instrument("before", "sphere.dscan")  # as saved before the app was offered
    until(lambda: all(i["ok"] for i in service.get_instruments()))
    assert {i["address"] for i in service.get_instruments()} == {dscan_app}
    service.add_columns("d-scan", "get_power", [{"name": "Power"}], every=0.2)
    until(lambda: service.get_latest().get("Power") == 3)


def test_instruments_come_back_with_the_app_and_after_an_outage(service, fake, settings_file):
    service.add_instrument("PPMS", "levylab.ppms", fake.address)
    service.add_instrument("Off", "any app", "tcp://127.0.0.1:9")
    until(lambda: service.get_instruments()[0]["ok"] and service.get_instruments()[1]["error"])
    assert service.get_instruments()[1]["error"] == "no answer from tcp://127.0.0.1:9"
    service.add_columns("PPMS", "get_temperature", [{"name": "Temperature"}], every=0.2)
    again = LockinRecorder("again", settings_file)
    until(lambda: again.get_latest().get("Temperature") == 4.2)
    again.close()


def test_a_lost_column_is_reported_and_the_log_goes_on(service, fake, monkeypatch):
    service.add_instrument("PPMS", "any app", fake.address)
    until(lambda: service.get_instruments()[0]["ok"])
    service.add_columns("PPMS", "getTemperature", [{"name": "Temperature", "field": "temperature"}], every=0.2)
    service.start_recording()
    until(lambda: service.get_latest().get("Temperature") == 4.2)
    reply = fake.reply
    monkeypatch.setattr(fake, "reply", lambda m, p: {"status": "lost"} if m == "getTemperature" else reply(m, p))
    until(lambda: service.get_columns()[0]["error"])
    rows = service.get_state()["rows"]
    until(lambda: service.get_state()["rows"] > rows + 3 and service.get_latest()["Temperature"] is None)
    monkeypatch.setattr(fake, "reply", reply)
    until(lambda: service.get_latest()["Temperature"] == 4.2 and not service.get_columns()[0]["error"])


def test_refusals(service):
    def refused(method, *args, **kwargs):
        with pytest.raises((RecorderError, ValueError, RuntimeError)) as caught:
            getattr(service, method)(*args, **kwargs)
        return str(caught.value)

    def ramp(**changes):
        return refused("start_sweep", {**SWEEP, "sweepChannels": [{**RAMP, **changes}]})

    assert "beyond 10 V" in ramp(End=12)
    assert "beyond 10 V" in ramp(End=float("nan"))
    assert "unknown pattern" in ramp(Pattern="Zigzag")
    assert "at least 2 values" in ramp(Pattern="Table", Table=[0.1])
    assert "beyond 10 V" in ramp(Pattern="Table", Table=[0, 11])
    assert "no output" in ramp(**{"Enable?": False})
    assert "not complete" in refused("start_sweep", {"sweepChannels": [RAMP]})
    assert "more than 0 s" in refused("start_sweep", {**SWEEP, "sweepTime": 0})
    assert "twice" in refused("start_sweep", {**SWEEP, "sweepChannels": [RAMP, RAMP]})
    assert "outside" in refused("sweep_output", 1, 0, 12, 1)
    assert "full path" in refused("configure", folder="relative")
    assert "0.05 s" in refused("configure", interval=0) and "0.05 s" in refused("configure", refresh=0)
    service.start_recording()
    assert "already" in refused("start_recording")
    assert "stop recording" in refused("quit")
    assert "stop recording" in refused("configure", lockin="tcp://localhost:1")
    service.stop_recording()


def test_a_relative_folder_is_inside_the_device_path(service, tmp_path):
    service._control_experiment = {"Experiment": {"Device Path": str(tmp_path)}}
    assert service.configure(folder="cooldown")["folder"] == str(tmp_path / "cooldown")


def test_the_lockin_can_be_changed_and_is_found_again(service, fake):
    service.configure(lockin="tcp://127.0.0.1:9")
    until(lambda: "no answer" in service.get_state()["lockin"]["error"])
    with pytest.raises(RecorderError, match="not connected"):
        service.start_recording()
    service.configure(lockin=fake.address)
    until(lambda: service.get_state()["lockin"]["receiving"])


def test_a_failed_save_at_the_end_can_be_retried(service, monkeypatch):
    service.start_recording()
    until(lambda: service.get_state()["rows"] > 3)
    path = service.get_state()["path"]
    append = DataFile.append
    monkeypatch.setattr(recorder, "sleep", lambda s: None)
    monkeypatch.setattr(DataFile, "append", lambda *a: (_ for _ in ()).throw(PermissionError("in use")))
    with pytest.raises(OSError, match="could not be saved"):
        service.stop_recording()
    monkeypatch.setattr(DataFile, "append", append)
    service.stop_recording()
    assert np.diff(load(path)["Time"]).max() < 0.5


def test_long_recordings_are_thinned_for_the_plots(service, monkeypatch):
    monkeypatch.setattr(instrument, "MAX_ROWS", 100)
    service._recorder.stop()
    service._rows, service._row_count = [], 0
    for i in range(1000):
        service._add_row({"Time": i})
    poll = service.poll(id=service._id)
    assert len(poll["rows"]) <= 100 and poll["rows"][0]["Time"] == 0 and poll["rows"][-1]["Time"] == 999
    assert [r["Time"] for r in service.poll(id=service._id, row=998)["rows"]] == [998, 999]


def test_another_program_on_the_port_is_named(fake):
    client = Client(int(fake.address.rpartition(":")[2]))
    with pytest.raises(RecorderError, match="used by another program"):
        client.connect()
    client.close()


def test_the_simulation(tmp_path):
    server = serve(None, sim=True)
    try:
        rec = server.station.instruments["recorder"]
        until(lambda: rec.get_state()["lockin"]["receiving"])
        with pytest.raises(RecorderError, match="simulation"):
            rec.configure(lockin="tcp://localhost:29170")
        client = Client(server.port)
        with pytest.raises(RecorderError, match="on the simulation"):
            client.connect(sim=False)
        client.close()
        rec.configure(folder=str(tmp_path))
        data = load(sweep(rec, 1, -0.1, 0.2, 1, wait=0))
        assert data["AO1"][0] == -0.1 and data["AO1"][-1] == pytest.approx(0.2, abs=0.02)
        np.testing.assert_allclose(data["AI2"], data["AO1"], atol=1e-4)
        until(lambda: rec.get_latest()["AO1"] == pytest.approx(0.2, abs=0.03))
        assert (data_dir() / "settings_sim.json").exists() and not (data_dir() / "settings.json").exists()
    finally:
        server.close()


def test_it_ends_when_the_window_that_started_it_is_gone(server, service, monkeypatch):
    monkeypatch.setattr(service_module, "IDLE_EXIT", 0.5)
    service.start_recording()
    import threading

    ended = threading.Thread(target=service_module.wait, args=(server, True))
    ended.start()
    time.sleep(1.5)
    assert ended.is_alive()  # it records
    service.stop_recording()
    ended.join(5)
    assert not ended.is_alive()
