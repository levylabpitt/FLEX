"""Lock-in 3.11 commands and live stream, against a fake lock-in on localhost."""
import json
import threading

import numpy as np
import pytest
import zmq

import flex.inst.levylab.Lockin as lockin_module
from flex.inst.levylab.lockin_stream import BlockPairer, LockinStream, StreamMessage

IDN = {"Model": "Multichannel Lock-in", "Firmware": "3.11.0.108"}


class FakeLockin:
    """Answers JSON-RPC like the lock-in; methods it doesn't know return an error."""

    def __init__(self, idn=IDN, fs=10000.0):
        self.fs, self.fs_out, self.requests = fs, 0.0, []
        self.replies = {"ACK": lambda p: "ACK",
                        "setSampling": lambda p: "ok",
                        "setFsOut": self.set_fs_out,
                        "getFsOut": lambda p: {"FsOut": self.applied()},
                        "getStreamInfo": lambda p: {"port": 29169, "running": True}}
        if idn is not None:
            self.replies["IDN"] = lambda p: idn
        self.socket = zmq.Context.instance().socket(zmq.REP)
        self.socket.setsockopt(zmq.LINGER, 0)
        self.address = f"tcp://127.0.0.1:{self.socket.bind_to_random_port('tcp://127.0.0.1')}"
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def set_fs_out(self, params):
        self.fs_out = params["FsOut"]
        return "ok"

    def applied(self):
        return self.fs / round(self.fs / self.fs_out) if self.fs_out else 100.0

    def serve(self):
        while not self.stopping.is_set():
            if not self.socket.poll(50):
                continue
            request = self.socket.recv_json()
            self.requests.append((request["method"], request["params"]))
            reply = self.replies.get(request["method"])
            body = {"result": reply(request["params"])} if reply else {
                "error": {"code": -32601, "message": "Method not found"}}
            self.socket.send_json({"jsonrpc": "2.0", "id": request["id"], **body})
        self.socket.close()

    def stop(self):
        self.stopping.set()
        self.thread.join()


class Publisher:
    def __init__(self):
        self.socket = zmq.Context.instance().socket(zmq.XPUB)
        self.socket.setsockopt(zmq.LINGER, 0)
        self.port = self.socket.bind_to_random_port("tcp://127.0.0.1")
        self.address = f"tcp://127.0.0.1:{self.port}"

    def wait_for_subscriber(self):
        assert self.socket.poll(3000), "no subscriber"
        self.socket.recv()

    def send(self, topic, header, data):
        payload = data.astype("<f8").tobytes() if isinstance(data, np.ndarray) else json.dumps(data).encode()
        self.socket.send_multipart([topic.encode(), json.dumps(header).encode(), payload])


@pytest.fixture
def connect(tmp_path, monkeypatch):
    monkeypatch.setattr(lockin_module, "logpath", str(tmp_path))
    opened = []

    def _connect(**kwargs):
        fake = FakeLockin(**kwargs)
        lockin = lockin_module.Lockin(fake.address)
        opened.append((fake, lockin))
        return lockin, fake

    yield _connect
    for fake, lockin in opened:
        lockin.close()
        fake.stop()
        for handler in lockin.logger.handlers[:]:
            handler.close()
            lockin.logger.removeHandler(handler)


@pytest.fixture
def publisher():
    pub = Publisher()
    yield pub
    pub.socket.close()


def waveform(topic, t0, values, dt=1e-3):
    side = topic.split(".")[1]
    data = np.atleast_2d(values)
    header = {"t0": t0, "dt": dt, "channels": [{side: i + 1} for i in range(len(data))],
              "samples": data.shape[1]}
    return StreamMessage(topic, header, data)


def test_set_fs_out_returns_the_applied_rate(connect):
    lockin, fake = connect()
    assert lockin.setFsOut(3000) == pytest.approx(10000 / 3)
    assert ("setFsOut", {"FsOut": 3000.0}) in fake.requests
    assert lockin.setFsOut(0) == 100.0


def test_set_sampling_does_not_send_an_output_rate(connect):
    lockin, fake = connect()
    lockin.setSampling(20000, 2000)
    assert fake.requests[-1] == ("setSampling", {"Fs": 20000, "#s": 2000})


def test_version_is_in_the_snapshot(connect):
    lockin, _ = connect()
    assert lockin.snapshot()["metadata"]["idn"] == IDN
    assert lockin.getStreamInfo()["port"] == 29169


def test_lockin_without_idn_still_connects(connect):
    lockin, _ = connect(idn=None)
    assert "idn" not in lockin.metadata
    lockin.setSampling(10000, 1000)


def test_driver_streams_waveforms_from_the_lockin_host(connect, publisher):
    lockin, _ = connect()
    data = np.arange(10.0).reshape(2, 5)
    header = {"t0": 1.8e9 + 2082844800, "seq": 1, "channels": [{"ai": 1}, {"ai": 3}],
              "samples": 5, "dt": 1e-3}
    with lockin.stream("waveforms.ai", port=publisher.port) as live:
        assert live.address == publisher.address
        publisher.wait_for_subscriber()
        publisher.send("waveforms.ai", header, data)
        message = live.receive()
    np.testing.assert_array_equal(message.channel(3), data[1])
    np.testing.assert_allclose(message.times(), 1.8e9 + 1e-3 * np.arange(5), rtol=0, atol=1e-6)


def test_gap_in_seq_is_counted_as_missed(publisher):
    with LockinStream(publisher.address, ["results"]) as live:
        publisher.wait_for_subscriber()
        for seq in (1, 2, 5):
            publisher.send("results", {"seq": seq}, {"AI1.Mean": seq})
        assert [live.receive().missed for _ in range(3)] == [0, 0, 2]


def test_unknown_topic_is_refused(publisher):
    with pytest.raises(ValueError, match="unknown topic"):
        LockinStream(publisher.address, ["waveform.ai"])


def test_ai_is_paired_with_ao_by_time():
    """AO buffers start 5 ms after the AI ones; AI reads twice the AO ramp."""
    pairs, blocks = BlockPairer(), []
    for k in range(4):
        t_ai = 100.0 + 0.1 * k + 1e-3 * np.arange(100)
        t_ao = t_ai + 5e-3
        for message in (waveform("waveforms.ao", t_ao[0], t_ao - 100),
                        waveform("waveforms.ai", t_ai[0], 2 * (t_ai - 100))):
            if (block := pairs.add(message)) is not None:
                blocks.append(block)
    assert len(blocks) == 3 and pairs.skipped == 1
    for block in blocks:
        ao, ai = block.iv(ai=1, ao=1, points=20)
        assert len(ao) == 20
        np.testing.assert_allclose(ai, 2 * ao, atol=1e-9)
