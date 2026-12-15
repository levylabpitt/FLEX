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

#: As measured on 3.11.0.108: 1000 samples at 13 kHz, AO buffers start 5.077 ms after AI ones.
DT, SAMPLES, AO_DELAY = 7.69230768482078e-05, 1000, 5.077e-3
T_START = 1797312184.691899


def buffer(topic, t0, channels, values, dt=DT):
    data = np.asarray(values, dtype=float).reshape(len(channels), -1)
    side = topic.split(".")[-1]
    header = {"t0": t0, "dt": dt, "channels": [{side: c} for c in channels],
              "samples": data.shape[1], "seq": 0}
    return StreamMessage(topic, header, data)


def sweep_stream(blocks, ao=lambda t: 0.5 * t, ai=lambda v: 2 * v):
    """The messages of a sweep, AO buffer first as the lock-in sends them: AO is a ramp in
    time, AI responds to it with ``ai(v)``, both read off the same clock."""
    span = SAMPLES * DT
    for k in range(blocks):
        t_ai = T_START + k * span
        t_ao = t_ai + AO_DELAY
        ao_t = t_ao + DT * np.arange(SAMPLES) - T_START
        ai_t = t_ai + DT * np.arange(SAMPLES) - T_START
        yield buffer("waveforms.ao", t_ao, [1, 2], np.concatenate([ao(ao_t), -ao(ao_t)]))
        yield buffer("waveforms.ai", t_ai, [1, 2], np.concatenate([0 * ai_t, ai(ao(ai_t))]))


def test_ai_samples_are_matched_with_the_outputs_at_the_same_moments():
    pairs = BlockPairer()
    blocks = [b for m in sweep_stream(5) if (b := pairs.add(m)) is not None]
    assert len(blocks) == 4 and pairs.skipped == 1  # the first AI buffer starts before any AO
    for block in blocks:
        v, i = block.iv(ai=2, ao=1)
        assert np.allclose(i, 2 * v)  # on the line: the 5 ms offset is taken out
        v, i = block.iv(ai=2, ao=1, points=20)
        assert len(v) == 20 and np.allclose(i, 2 * v)
    assert pairs.add(buffer("results", None, [1], [0])) is None


def test_pairing_on_equal_t0_alone_would_have_been_wrong():
    """What the first version did, on the real offset: AI against the AO buffer with
    the "same" block is off by 66 samples."""
    messages = list(sweep_stream(2))
    ao, ai = messages[2], messages[3]
    assert not np.allclose(ai.channel(2), 2 * ao.channel(1))


def test_an_ai_buffer_whose_outputs_were_missed_is_skipped():
    pairs = BlockPairer()
    messages = list(sweep_stream(6))
    del messages[6]  # the AO buffer of block 3 is lost
    blocks = [b for m in messages if (b := pairs.add(m)) is not None]
    assert pairs.skipped == 3 and len(blocks) == 3
    assert all(np.allclose(i, 2 * v) for i, v in (b.iv(2, 1)[::-1] for b in blocks))


def test_the_live_iv_curve_builds_up_and_starts_over_with_a_sweep():
    live = LiveData(iv=(2, 1), points=5)
    for message in sweep_stream(5):
        live.add(message)
    assert len(live.iv_x) == 4 * 5 and np.allclose(live.iv_y, 2 * np.array(live.iv_x))
    assert live.buffers == 5 and set(live.buffer) == {1, 2} and len(live.strip[2]) == 5
    live.add(StreamMessage("state", {"seq": 1}, {"state": "sweeping"}))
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
        for m in sweep_stream(5):  # AO ramp on AO1, AI2 = 2 x AO1, AO 5 ms behind AI
            self.pub.send_multipart([m.topic.encode(), json.dumps(m.header).encode(),
                                     struct.pack(f"<{m.data.size}d", *m.data.ravel())])
            time.sleep(0.01)
        header = {"t0": T_START + 5 * SAMPLES * DT, "dt": DT, "channels": [{"ai": 1}], "seq": 0}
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
        result = namespace["run"](SimpleNamespace(lockin=lockin), ai=2, ao=1, sweep_time=0.1)
    finally:
        lockin.close()
        fake.close()
    assert len(result["ao_V"]) == 4 * 20  # the first AI buffer starts before any AO one
    assert np.allclose(result["ai_V"], 2 * np.array(result["ao_V"]))
    assert fake.dc == {1: 0.0}  # the output went back to zero
    assert list((tmp_path / "data").rglob("*"))  # the experiment was recorded


pytest.importorskip("flex_mcp")
