"""Multichannel Lock-in 3.11: the output-rate commands, the version saved with the data,
and the live data stream, against a fake lock-in and a fake stream publisher."""

import json
import struct

import numpy as np
import pytest
import zmq

from flex.protocols.testing import FakeIFServer
from flex_drivers.levylab.lockin import Lockin
from flex_drivers.levylab.lockin_stream import LockinStream

IDN = {"Model": "Multichannel Lock-in", "Firmware": "3.11.0.108"}


class FakeLockin:
    """The command side: keeps the requested output rate and applies Fs / n like 3.11."""

    def __init__(self, fs=10000.0, samples=1000):
        self.fs, self.samples, self.requested = fs, samples, 0.0
        self.server = FakeIFServer({
            "IDN": IDN,
            "setFsOut": self.set_fs_out,
            "getFsOut": lambda _: {"FsOut": self.applied()},
            "setSampling": lambda p: "ok",
            "getStreamInfo": {"port": 29169, "running": True, "topics": ["state", "results"]},
        })

    def set_fs_out(self, params):
        self.requested = params["FsOut"]
        return "ok"

    def applied(self):
        if self.requested <= 0:
            return self.fs / 100
        n = min(max(round(self.fs / self.requested), 1), self.samples)
        return self.fs / n


@pytest.fixture
def lockin():
    fake = FakeLockin()
    with fake.server, Lockin(address=fake.server.address) as li:
        yield li, fake.server


def test_the_output_rate_has_its_own_commands(lockin):
    li, server = lockin
    assert li.set_fs_out(3000) == pytest.approx(10000 / 3)  # Fs divided by a whole number
    assert server.requests[-2]["params"] == {"FsOut": 3000.0}
    assert li.set_fs_out(0) == 100.0  # automatic
    assert li.get_fs_out() == 100.0
    li.set_sampling(20000, 2000)
    assert server.requests[-1]["params"] == {"Fs": 20000, "#s": 2000}  # no Fs_Out in it


def test_stream_info(lockin):
    li, _ = lockin
    assert li.get_stream_info()["port"] == 29169


def test_the_lockin_version_is_saved_with_the_data(lockin):
    li, _ = lockin
    assert li.metadata["idn"] == IDN
    assert li.snapshot(read=False)["metadata"]["idn"]["Firmware"] == "3.11.0.108"


def test_an_old_lockin_without_idn_still_connects():
    with FakeIFServer({"IDN": lambda _: (_ for _ in ()).throw(RuntimeError("no IDN"))}) as server:
        with Lockin(address=server.address) as li:
            assert "idn" not in li.metadata


# -- the live stream ----------------------------------------------------------------


class Publisher:
    """A fake lock-in stream: an XPUB socket that waits for a subscriber."""

    def __init__(self):
        self.socket = zmq.Context.instance().socket(zmq.XPUB)
        self.socket.setsockopt(zmq.LINGER, 0)
        self.port = self.socket.bind_to_random_port("tcp://127.0.0.1")
        self.address = f"tcp://127.0.0.1:{self.port}"

    def wait_for_subscribers(self, count=1):
        seen = []
        while len(seen) < count:
            assert self.socket.poll(3000), "no subscriber arrived"
            frame = self.socket.recv()
            if frame[:1] == b"\x01":
                seen.append(frame[1:].decode())
        return seen

    def send(self, topic, header, data):
        payload = json.dumps(data).encode() if isinstance(data, (dict, list, str)) else data
        self.socket.send_multipart([topic.encode(), json.dumps(header).encode(), payload])

    def close(self):
        self.socket.close(linger=0)


@pytest.fixture
def publisher():
    pub = Publisher()
    yield pub
    pub.close()


def waveform(channels, samples):
    data = np.arange(len(channels) * samples, dtype=float).reshape(len(channels), samples)
    return data, struct.pack(f"<{data.size}d", *data.ravel())


def test_waveforms_arrive_as_arrays_with_their_times(publisher):
    with LockinStream(publisher.address, ["waveforms.ai"]) as live:
        assert publisher.wait_for_subscribers() == ["waveforms.ai"]
        data, raw = waveform([1, 3], 5)
        t0 = 1_800_000_000.0
        publisher.send("waveforms.ai", {"t0": t0, "seq": 7, "channels": [1, 3], "samples": 5,
                                        "dt": 1e-3}, raw)
        message = live.receive()
    assert message.topic == "waveforms.ai" and message.seq == 7
    np.testing.assert_array_equal(message.data, data)
    np.testing.assert_array_equal(message.channel(3), data[1])
    np.testing.assert_allclose(message.times(), t0 + 1e-3 * np.arange(5))


def test_the_header_the_real_lockin_sends(publisher):
    """Copied from Multichannel Lock-in 3.11.0.108 (simulated): channels are objects,
    t0 an ISO time in UTC."""
    header = {"t0": "2026-12-15T04:41:50.663107Z", "dt": 7.69230767136671e-05,
              "schemaVersion": 1, "encoding": "f64le",
              "channels": [{"ai": 1}, {"ai": 2}, {"ai": 3}, {"ai": 4}], "samples": 1000, "seq": 0}
    with LockinStream(publisher.address, ["waveforms"]) as live:
        publisher.wait_for_subscribers()
        data, raw = waveform([1, 2, 3, 4], 1000)
        publisher.send("waveforms.ai", header, raw)
        message = live.receive()
    assert message.data.shape == (4, 1000) and message.channel_numbers == [1, 2, 3, 4]
    np.testing.assert_array_equal(message.channel(3), data[2])
    np.testing.assert_array_equal(message.channel({"ai": 4}), data[3])
    assert message.t0 == pytest.approx(1797309710.663107)
    assert message.times()[-1] - message.times()[0] == pytest.approx(999 * header["dt"])


def test_a_labview_timestamp_is_read_as_unix_time(publisher):
    with LockinStream(publisher.address, ["sweep"]) as live:
        publisher.wait_for_subscribers()
        _, raw = waveform([1], 3)
        publisher.send("sweep.x", {"t0": 1_800_000_000.0 + 2082844800.0, "seq": 1,
                                   "channels": [1], "dt": 0.5}, raw)
        message = live.wait_for("sweep.x")
    assert message.t0 == pytest.approx(1_800_000_000.0)


def test_a_gap_in_seq_counts_the_missed_messages(publisher):
    with LockinStream(publisher.address, ["results"]) as live:
        publisher.wait_for_subscribers()
        for seq in (1, 2, 5):
            publisher.send("results", {"t0": 0, "seq": seq}, {"AI1.Ref1.X": seq})
        messages = live.collect(1.0)
    assert [m.data["AI1.Ref1.X"] for m in messages] == [1, 2, 5]
    assert [m.missed for m in messages] == [0, 0, 2] and live.missed == 2


def test_only_the_subscribed_topics_arrive(publisher):
    with LockinStream(publisher.address, ["state"], timeout=0.3) as live:
        publisher.wait_for_subscribers()
        publisher.send("results", {"seq": 1}, {"x": 1})
        publisher.send("state", {"seq": 1}, "sweeping")
        assert [m.data for m in live] == ["sweeping"]  # iteration ends after the timeout


def test_the_driver_opens_the_stream_on_the_lockin_pc(lockin, publisher):
    li, _ = lockin
    with li.stream("results", port=publisher.port) as live:
        assert live.address == publisher.address
        publisher.wait_for_subscribers()
        publisher.send("results", {"seq": 1}, {"AI1.Mean": 0.25})
        assert live.receive().data == {"AI1.Mean": 0.25}


def test_an_unknown_topic_is_refused(publisher):
    with pytest.raises(ValueError, match="unknown topic"):
        LockinStream(publisher.address, ["waveform.ai"])
