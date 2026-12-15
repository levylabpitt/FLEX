"""Lock-in stream in use: pairing AI and AO buffers, the live I-V view's data, the
stream from a run script, and the guide's own example run against a fake lock-in."""

import json
import re
import struct
import threading
import time
from importlib.resources import files
from types import SimpleNamespace

import numpy as np
import pytest
import zmq

from flex.instrument.rules import is_local, is_read
from flex.protocols.testing import FakeIFServer
from flex_drivers.levylab.lockin import Lockin
from flex_drivers.levylab.lockin_live import LiveData
from flex_drivers.levylab.lockin_stream import BlockPairer, StreamMessage, open_stream


def buffer(topic, t0, channels, values):
    data = np.asarray(values, dtype=float).reshape(len(channels), -1)
    side = topic.split(".")[-1]
    header = {"t0": t0, "dt": 1e-3, "channels": [{side: c} for c in channels],
              "samples": data.shape[1], "seq": 0}
    return StreamMessage(topic, header, data)


def test_ai_and_ao_buffers_pair_by_their_start_time():
    pairs = BlockPairer()
    ramp = np.linspace(0, 1, 100)
    assert pairs.add(buffer("waveforms.ao", "2026-12-15T00:00:00Z", [1], ramp)) is None
    assert pairs.add(buffer("waveforms.ai", "2026-12-15T00:00:01Z", [1], ramp)) is None
    block = pairs.add(buffer("waveforms.ai", "2026-12-15T00:00:00Z", [1], 2 * ramp))
    assert block is not None and block.ai.header["t0"] == block.ao.header["t0"]
    v, i = block.iv(ai=1, ao=1, points=10)
    assert len(v) == 10 and np.allclose(i, 2 * v)  # averaged down, still on the line
    assert pairs.add(buffer("results", "x", [1], [0])) is None


def test_an_unpaired_buffer_is_forgotten_eventually():
    pairs = BlockPairer(keep=3)
    for k in range(10):
        pairs.add(buffer("waveforms.ai", f"t{k}", [1], [0.0, 1.0]))
    assert len(pairs._waiting) == 3


def test_the_live_iv_curve_builds_up_and_starts_over_with_a_sweep():
    live = LiveData(iv=(2, 1), points=5)
    for k in range(4):
        v = np.linspace(k, k + 1, 50)
        live.add(buffer("waveforms.ao", f"t{k}", [1, 2], np.concatenate([v, -v])))
        live.add(buffer("waveforms.ai", f"t{k}", [1, 2], np.concatenate([0 * v, 0.5 * v])))
    assert len(live.iv_x) == 20 and np.allclose(live.iv_y, 0.5 * np.array(live.iv_x))
    assert live.buffers == 4 and set(live.buffer) == {1, 2} and len(live.strip[2]) == 4
    live.add(StreamMessage("state", {"seq": 1}, "sweeping"))
    assert live.iv_x == [] and live.sweeps == 1 and live.state == "sweeping"


def test_run_scripts_reach_the_stream_through_the_station():
    assert is_read(Lockin, "get_stream_address")  # a read operation: offered to scripts
    assert is_local(Lockin, "stream")  # a socket cannot travel through the station
    with FakeIFServer({"IDN": {}}) as server, Lockin(address=server.address) as li:
        assert li.get_stream_address() == f"{server.address.rsplit(':', 1)[0]}:29169"
        remote = SimpleNamespace(get_stream_address=lambda: li.get_stream_address(port=12345))
        with open_stream(remote, "results") as live:
            assert live.address.endswith(":12345") and live.topics == ("results",)


# -- the guide's example run, against a fake lock-in ---------------------------------


class FakeSweepingLockin:
    """Commands on a fake IF server, data on an XPUB: "start sweep" publishes an AO ramp
    and AI = 2 x AO in blocks, then the sweep's end."""

    def __init__(self):
        self.pub = zmq.Context.instance().socket(zmq.XPUB)
        self.pub.setsockopt(zmq.LINGER, 0)
        self.port = self.pub.bind_to_random_port("tcp://127.0.0.1")
        self.state = "idle"
        self.dc = {}
        self.server = FakeIFServer({
            "IDN": {"firmware": "3.11.0.108"},
            "getState": lambda _: self.state,
            "setState": self.set_state,
            "setSweep": lambda p: "ok",
            "setAO_DC": lambda p: self.dc.update({p["Channel"]: p["DC"]}) or "ok",
        })

    def set_state(self, params):
        self.state = "sweeping" if params["State"] == "start sweep" else "started"
        if self.state == "sweeping":
            threading.Thread(target=self._publish, daemon=True).start()
        return "ok"

    def _publish(self):
        time.sleep(0.2)
        for k in range(5):
            ao = np.linspace(0.1 * k, 0.1 * (k + 1), 100)
            t0 = f"2026-12-15T00:00:0{k}Z"
            for topic, values in (("waveforms.ao", ao), ("waveforms.ai", 2 * ao)):
                side = topic.split(".")[1]
                header = {"t0": t0, "dt": 1e-3, "channels": [{side: 1}], "samples": 100, "seq": k}
                self.pub.send_multipart([topic.encode(), json.dumps(header).encode(),
                                         struct.pack("<100d", *values)])
            time.sleep(0.02)
        header = {"t0": "2026-12-15T00:00:05Z", "dt": 1e-3, "channels": [{"ai": 1}], "seq": 0}
        self.pub.send_multipart([b"sweep.ai", json.dumps(header).encode(), struct.pack("<2d", 0, 1)])
        self.state = "started"

    def close(self):
        self.server.stop()
        self.pub.close(linger=0)


def guide_example() -> str:
    text = files("flex_mcp").joinpath("skills/flex-run/SKILL.md").read_text(encoding="utf-8")
    section = text.split("## Live data from the LevyLab lock-in", 1)[1]
    return re.search(r"```python\n(.*?)```", section, re.S).group(1)


def test_the_guides_example_run_records_an_iv_sweep(tmp_path, monkeypatch):
    config = tmp_path / "flex.toml"
    config.write_text(f'[data]\nroot = "{(tmp_path / "data").as_posix()}"\n')
    monkeypatch.setenv("FLEX_CONFIG", str(config))
    fake = FakeSweepingLockin()
    try:
        lockin = Lockin(address=fake.server.address)
        lockin.get_stream_address = lambda port=None: f"tcp://127.0.0.1:{fake.port}"
        namespace: dict = {}
        exec(guide_example(), namespace)
        result = namespace["run"](SimpleNamespace(lockin=lockin), sweep_time=0.1)
    finally:
        lockin.close()
        fake.close()
    assert len(result["ao_V"]) == 5 * 20
    assert np.allclose(result["ai_V"], 2 * np.array(result["ao_V"]))
    assert fake.dc == {1: 0.0}  # the output went back to zero
    assert list((tmp_path / "data").rglob("*"))  # the experiment was recorded


pytest.importorskip("flex_mcp")
