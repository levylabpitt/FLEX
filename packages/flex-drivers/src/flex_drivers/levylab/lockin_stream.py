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
from collections import deque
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
    """One AI buffer with what the outputs were at each of its samples' times."""

    ai: StreamMessage
    #: the times (Unix s) and values of the AO buffers that cover this AI buffer
    ao_times: np.ndarray
    ao_values: dict[Any, np.ndarray]

    def ao(self, channel: int) -> np.ndarray:
        """AO ``channel``'s value at each AI sample's time."""
        if channel not in self.ao_values:
            raise KeyError(f"AO channel {channel} is not in the stream (it has {list(self.ao_values)})")
        return np.interp(self.ai.times(), self.ao_times, self.ao_values[channel])

    def iv(self, ai: int, ao: int, points: int | None = None) -> tuple[np.ndarray, np.ndarray]:
        """(AO values, AI values) of one channel each, at the same times, averaged down
        to ``points`` per buffer if given: the points of an I-V curve."""
        x, y = self.ao(ao), self.ai.channel(ai)
        return (_reduce(x, points), _reduce(y, points)) if points else (x, y)


class BlockPairer:
    """Matches each ``waveforms.ai`` buffer with the outputs at the same moments.

    Feed it every message; it returns a :class:`Block` once the AO buffers covering an
    AI buffer's time span have arrived. It goes by the buffers' times, not by equal
    ``t0`` values: the AO and AI buffers of one block can start a few ms apart (5 ms
    on 3.11.0.108), so an AI buffer usually needs the end of the previous AO buffer.
    An AI buffer whose outputs were missed (a gap in the stream) is skipped.
    """

    def __init__(self, keep: int = 32):
        self._ao: deque[StreamMessage] = deque(maxlen=keep)
        self._ai: deque[StreamMessage] = deque(maxlen=keep)
        self._ready: deque[Block] = deque()
        self.skipped = 0

    def add(self, message: StreamMessage) -> Block | None:
        if message.topic in ("waveforms.ai", "waveforms.ao") and _span(message) is not None:
            (self._ai if message.topic == "waveforms.ai" else self._ao).append(message)
            self._match()
        return self._ready.popleft() if self._ready else None

    def _match(self) -> None:
        while self._ai:
            ai = self._ai[0]
            start, end, dt = _span(ai)
            if not self._ao or _span(self._ao[-1])[1] < end - dt:
                return  # its outputs have not all arrived yet
            self._ai.popleft()
            cover = [m for m in self._ao if _span(m)[1] >= start - dt and _span(m)[0] <= end + dt]
            spans = [_span(m) for m in cover]
            contiguous = all(b[0] - a[1] <= 2 * max(a[2], dt) for a, b in zip(spans, spans[1:], strict=False))
            if not cover or spans[0][0] > start + dt or spans[-1][1] < end - dt or not contiguous:
                self.skipped += 1
                continue
            times = np.concatenate([m.times() for m in cover])
            values = {ch: np.concatenate([m.channel(ch) for m in cover])
                      for ch in cover[0].channel_numbers}
            self._ready.append(Block(ai=ai, ao_times=times, ao_values=values))


def _span(message: StreamMessage) -> tuple[float, float, float] | None:
    """(first sample time, last sample time, dt) of a waveform message, or None."""
    if message.t0 is None or message.dt is None or not isinstance(message.data, np.ndarray):
        return None
    return message.t0, message.t0 + message.dt * (message.data.shape[-1] - 1), message.dt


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
