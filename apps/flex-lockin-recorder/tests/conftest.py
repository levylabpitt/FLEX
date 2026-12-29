import json
import time

import numpy as np
import pytest

from flex.appkit import AppServer
from flex_drivers.levylab.lockin import Lockin
from flex_lockin_recorder import TITLE, metadata, recorder
from flex_lockin_recorder.instrument import LockinRecorder
from flex_lockin_recorder.service import NAME
from flex_lockin_recorder.sim import SimulatedLockin


class FakeLockin(SimulatedLockin):
    """The simulation with exact values and faults: AI1 reads twice AO1, X1 is a sample counter in the
    time log and 3 AO1 in a sweep. It also answers as a PPMS."""

    def __init__(self):
        self.channels, self.counter = [1, 2], 0
        self.silent = self.skip_sweep_topics = self.ignore_sweeps = self.forget_stopped = False
        super().__init__()
        self.levels = {1: 0.1, 2: 0.1}

    def reply(self, method, params):
        if self.ignore_sweeps and method == "setState" and params["State"] == "start sweep":
            return "ok"
        reply = {"getTemperature": {"temperature": 4.2, "status": "Stable", "finished": True},
                 "getMagnet": {"field": 0, "status": "Charging", "finished": False},
                 "HELP": ["ACK", "HELP", "IDN", "GET", "SET", "getTemperature", "getMagnet"]}.get(method)
        if reply is not None:
            return reply
        reply = super().reply(method, params)
        if method == "getAOconfig":
            return [{**output, "Amplitude": 0.001, "Offset": 0.1} for output in reply]
        return reply

    def send(self, topic, t0, data, **header):
        if (topic == "results" and self.silent) or (topic.startswith("sweep.") and self.skip_sweep_topics):
            return
        super().send(topic, t0, data, **header)

    def results(self):
        if self.silent:
            return {}
        size = 2 + self.counter % 2
        x = np.arange(self.counter, self.counter + size, dtype=float).tolist()
        self.counter += size
        values = {}
        for c in self.channels:
            values |= {f"AO{c}.Mean": [0.1] * size, f"AI{c}.Mean": [0.2] * size, f"AI{c}.Ref1.X": x,
                       f"AI{c}.Ref1.Y": [0.0] * size, f"AI{c}.Ref1.R": x, f"AI{c}.Ref1.Theta": [0.0] * size}
        return {"Time Stamp": "", "Results (Dictionary)": [{"key": k, "value": v} for k, v in values.items()]}

    def finish_sweep(self):
        self.state = "started"
        ramp, dt = self.config["sweepChannels"][0], 0.0298
        ao = np.linspace(ramp["Start"], ramp["End"], int(self.config["sweepTime"] / dt))
        if self.stopped_at:
            if self.forget_stopped:
                return
            ao = ao[:max(1, int((self.stopped_at - self.sweep_t0) / dt))]
        self.send_sweep({k: [scale * ao, 0 * ao] for k, scale in (("AO", 1), ("AI", 2), ("X", 3), ("Y", 4))}, dt)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Away from this PC's FLEX, settings and Configure Experiment."""
    config = tmp_path / "flex.toml"
    config.write_text(f'[data]\nroot = "{tmp_path.as_posix()}"\n[server]\nport = 1\n', encoding="utf-8")
    monkeypatch.setenv("FLEX_CONFIG", str(config))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(metadata, "control_experiment", lambda: {})
    monkeypatch.setattr(recorder, "SAVE_EVERY", 0.3)
    monkeypatch.setattr(recorder, "SILENCE", 0.5)


@pytest.fixture
def fake():
    fake = FakeLockin()
    yield fake
    fake.stop()


@pytest.fixture
def lockin(fake):
    lockin = Lockin("lockin", fake.address)
    yield lockin
    lockin.close()


@pytest.fixture
def settings_file(fake, tmp_path):
    path = tmp_path / "lockin-recorder" / "settings.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"lockin": fake.address, "stream_port": fake.port, "interval": 0.2, "name": "SA1",
                                "folder": str(tmp_path / "log")}))
    return path


@pytest.fixture
def service(settings_file):
    """The recorder itself."""
    service = LockinRecorder(NAME, settings_file)
    until(lambda: service.get_state()["lockin"]["receiving"])
    yield service
    service.close()


@pytest.fixture
def server(service):
    """The recorder served, as FLEX and the window reach it."""
    server = AppServer(TITLE, {NAME: service}, None)
    service.held_by = server.lease
    yield server
    server.close()


def until(condition, timeout=20):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)
