"""The Multichannel Lock-in's live data stream (3.11+): subscribe instead of polling.

The lock-in publishes on a ZeroMQ XPUB socket, port 29169 (commands stay on 29170).
Each message has three frames: the topic, a JSON header, and the data. ``state`` and
``results`` data is JSON; waveform and sweep data is little-endian float64, channel
by channel. The header has a timestamp ``t0`` and a per-topic sequence number
``seq`` (a gap means missed messages); waveform and sweep headers also give the
channels, the samples per channel and ``dt``.

::

    with lockin.stream("waveforms.ai") as live:
        for message in live:              # blocks; stops after `timeout` of silence
            times, data = message.times(), message.data   # data: (channels, samples)
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import numpy as np
import zmq

STREAM_PORT = 29169
TOPICS = ("state", "results", "waveforms.ai", "waveforms.ao", "sweep.ai", "sweep.ao",
          "sweep.x", "sweep.y")
#: LabVIEW timestamps count seconds from 1904-01-01; Unix ones from 1970-01-01.
_LABVIEW_EPOCH_OFFSET = 2082844800.0
_JSON_TOPICS = ("state", "results")


@dataclass
class StreamMessage:
    """One message from the stream."""

    topic: str
    header: dict[str, Any]
    #: JSON (``state``, ``results``) or a float64 array of shape (channels, samples)
    data: Any
    #: messages of this topic missed just before this one (from a gap in ``seq``)
    missed: int = 0
    received_at: float = field(default_factory=time.time)

    @property
    def seq(self) -> int | None:
        return self.header.get("seq")

    @property
    def channels(self) -> list:
        """The header's channel list as the lock-in sends it, e.g. ``[{"ai": 1}, {"ai": 2}]``."""
        return list(_first(self.header, "channels", "Channels", "channel", default=[]) or [])

    @property
    def channel_numbers(self) -> list:
        """The channel numbers, in data order: ``[1, 2]`` for ``[{"ai": 1}, {"ai": 2}]``."""
        return [_channel_number(c) for c in self.channels]

    @property
    def dt(self) -> float | None:
        dt = _first(self.header, "dt", "dT", "Dt")
        return None if dt is None else float(dt)

    @property
    def t0(self) -> float | None:
        """The time of the first sample, in Unix seconds, from the header's ``t0``."""
        return _unix_time(self.header.get("t0"))

    def times(self) -> np.ndarray:
        """Each sample's time in Unix seconds: ``t0 + i * dt``. The lock-in takes these
        from the acquired data, so they line up with other timestamped records (a stage's
        start time, say) to the accuracy of the two PCs' clocks."""
        if self.dt is None or self.t0 is None or not isinstance(self.data, np.ndarray):
            raise ValueError(f"'{self.topic}' messages carry no time axis")
        return self.t0 + self.dt * np.arange(self.data.shape[-1])

    def channel(self, number: int | dict) -> np.ndarray:
        """The samples of one channel: by its number (``1`` for ``{"ai": 1}``), or by the
        header's own entry when one number is not enough to tell channels apart."""
        keys = self.channels if isinstance(number, dict) else self.channel_numbers
        if number not in keys:
            raise KeyError(f"channel {number} is not in this message (it has {keys})")
        return self.data[keys.index(number)]


class LockinStream:
    """A subscription to the lock-in's live data. Iterate it, or call :meth:`receive`.

    Args:
        address: ``tcp://host:29169``.
        topics: what to receive; a group name (``waveforms``, ``sweep``) gets the group.
        timeout: seconds of silence after which :meth:`receive` returns None and
            iteration stops.
    """

    def __init__(self, address: str, topics: Sequence[str] = ("results",), *, timeout: float = 5.0):
        unknown = [t for t in topics if not any(k == t or k.startswith(t + ".") for k in TOPICS)]
        if unknown:
            raise ValueError(f"unknown topic(s) {unknown}; the lock-in publishes {list(TOPICS)}")
        self.address = address
        self.topics = tuple(topics)
        self.timeout = timeout
        self._seq: dict[str, int] = {}
        self.missed = 0
        self._socket = zmq.Context.instance().socket(zmq.SUB)
        self._socket.setsockopt(zmq.LINGER, 0)
        self._socket.setsockopt(zmq.RCVHWM, 1000)
        for topic in self.topics:
            self._socket.setsockopt_string(zmq.SUBSCRIBE, topic)
        self._socket.connect(address)

    def receive(self, timeout: float | None = None) -> StreamMessage | None:
        """The next message, or None after ``timeout`` seconds (default: the stream's)."""
        if self._socket is None:
            raise RuntimeError("the stream is closed")
        wait = self.timeout if timeout is None else timeout
        if not self._socket.poll(int(wait * 1000), zmq.POLLIN):
            return None
        return self._parse(self._socket.recv_multipart())

    def collect(self, duration: float, topic: str | None = None) -> list[StreamMessage]:
        """Every message (of ``topic``, if given) that arrives within ``duration`` seconds."""
        end = time.monotonic() + duration
        out = []
        while (left := end - time.monotonic()) > 0:
            message = self.receive(left)
            if message is not None and (topic is None or message.topic.startswith(topic)):
                out.append(message)
        return out

    def wait_for(self, topic: str, timeout: float | None = None) -> StreamMessage:
        """The next message of ``topic`` (e.g. ``sweep.x``, sent when a sweep ends)."""
        end = time.monotonic() + (self.timeout if timeout is None else timeout)
        while (left := end - time.monotonic()) > 0:
            message = self.receive(left)
            if message is not None and message.topic.startswith(topic):
                return message
        raise TimeoutError(f"no '{topic}' message from the lock-in within the timeout")

    def __iter__(self) -> Iterator[StreamMessage]:
        while (message := self.receive()) is not None:
            yield message

    def close(self) -> None:
        if self._socket is not None:
            self._socket.close(linger=0)
            self._socket = None

    def __enter__(self) -> LockinStream:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- internals ---------------------------------------------------------

    def _parse(self, frames: list[bytes]) -> StreamMessage:
        if len(frames) != 3:
            raise ValueError(f"a lock-in stream message has 3 frames, this one {len(frames)}")
        topic = frames[0].decode()
        header = json.loads(frames[1] or b"{}")
        if topic.startswith(_JSON_TOPICS):
            data: Any = json.loads(frames[2]) if frames[2] else None
        else:
            data = _samples(frames[2], header)
        missed = 0
        seq = header.get("seq")
        if isinstance(seq, int):
            last = self._seq.get(topic)
            if last is not None and seq > last + 1:
                missed = seq - last - 1
                self.missed += missed
            self._seq[topic] = seq
        return StreamMessage(topic, header, data, missed)


def open_stream(lockin: Any, *topics: str, timeout: float = 5.0) -> LockinStream:
    """Subscribe to a lock-in's live data, given the lock-in itself: a :class:`Lockin`
    or the station's ``station.lockin`` in a run script (the stream is read-only, and
    the run runs on the station's PC, where the lock-in's address points)."""
    return LockinStream(lockin.get_stream_address(), topics or ("results",), timeout=timeout)


@dataclass
class Block:
    """The input and output of one acquisition block: AI and AO buffers with the same
    start time (the lock-in gives both the block's ``t0``)."""

    ai: StreamMessage
    ao: StreamMessage

    def iv(self, ai: int, ao: int, points: int | None = None) -> tuple[np.ndarray, np.ndarray]:
        """(AO values, AI values) of one channel each, averaged down to ``points`` per
        block if given: the points of an I-V curve, measured against what was applied."""
        x, y = self.ao.channel(ao), self.ai.channel(ai)
        return (_reduce(x, points), _reduce(y, points)) if points else (x, y)


class BlockPairer:
    """Pairs ``waveforms.ai`` and ``waveforms.ao`` messages by their start time. Feed it
    every message; it returns a :class:`Block` when both halves of one have arrived."""

    def __init__(self, keep: int = 32):
        self._waiting: dict[tuple[str, Any], StreamMessage] = {}
        self._keep = keep

    def add(self, message: StreamMessage) -> Block | None:
        side = {"waveforms.ai": "ai", "waveforms.ao": "ao"}.get(message.topic)
        if side is None:
            return None
        t0 = message.header.get("t0")
        other = self._waiting.pop(("ao" if side == "ai" else "ai", t0), None)
        if other is None:
            self._waiting[(side, t0)] = message
            while len(self._waiting) > self._keep:  # the other half was missed: forget it
                self._waiting.pop(next(iter(self._waiting)))
            return None
        return Block(ai=message, ao=other) if side == "ai" else Block(ai=other, ao=message)


def state_name(message: StreamMessage) -> str | None:
    """The state a ``state`` message reports (``"sweeping"``, ``"idle"``...)."""
    data = message.data
    if isinstance(data, dict):
        data = _first(data, "State", "state", "value")
    return str(data).lower() if data is not None else None


def _reduce(values: np.ndarray, points: int) -> np.ndarray:
    """Average consecutive samples down to ``points`` values."""
    points = max(1, min(points, values.size))
    usable = values.size - values.size % points
    return values[:usable].reshape(points, -1).mean(axis=1)


def _samples(raw: bytes, header: dict) -> np.ndarray:
    values = np.frombuffer(raw, dtype="<f8")
    channels = _first(header, "channels", "Channels", "channel")
    count = len(channels) if isinstance(channels, list) else channels
    per_channel = _first(header, "samples", "samples_per_channel", "#s", "n")
    if isinstance(count, int) and count > 0 and values.size % count == 0:
        return values.reshape(count, -1)
    if isinstance(per_channel, int) and per_channel > 0 and values.size % per_channel == 0:
        return values.reshape(-1, per_channel)
    return values.reshape(1, -1)


def _channel_number(entry: Any) -> Any:
    """``{"ai": 1}`` -> 1; a plain number stays; anything else is returned as it is."""
    if isinstance(entry, dict):
        numbers = [v for v in entry.values() if isinstance(v, int) and not isinstance(v, bool)]
        return numbers[0] if len(numbers) == 1 else entry
    return entry


def _first(header: dict, *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in header:
            return header[key]
    return default


def _unix_time(t0: Any) -> float | None:
    if t0 is None:
        return None
    if isinstance(t0, (int, float)):
        return float(t0) - _LABVIEW_EPOCH_OFFSET if t0 > 3e9 else float(t0)
    try:
        return datetime.fromisoformat(str(t0).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
