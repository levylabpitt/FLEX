"""The window's connection to the recorder, on a thread so that the window never waits."""

from __future__ import annotations

import queue
from collections.abc import Callable
from itertools import count

from PySide6.QtCore import QThread, Signal

from flex.client import Subscription
from flex_lockin_recorder.instrument import RecorderError
from flex_lockin_recorder.service import Client

POLL = 0.2  # s


class Link(QThread):
    connected = Signal()
    status = Signal(dict)
    lost = Signal(str)
    others = Signal(str, str)  # a client that is not this window, and what it called
    _answered = Signal(int, object, str)

    def __init__(self, port: int, sim: bool = False):
        super().__init__()
        self._client, self._sim = Client(port), sim
        self._events: Subscription | None = None
        self._requests: queue.Queue = queue.Queue()
        self._seen = {"id": 0, "row": 0, "event": 0, "sweep": 0, "point": 0}
        self._callbacks: dict[int, Callable[[object, str], None]] = {}
        self._numbers = count(1)
        self._answered.connect(self._deliver)

    def ask(self, method: str, then: Callable[[object, str], None] | None = None, **params) -> None:
        """Send a command. ``then(result, error)`` is called in the window's thread; error is "" if it worked."""
        number = next(self._numbers)
        if then:
            self._callbacks[number] = then
        self._requests.put((number, method, params))

    def finish(self) -> None:
        self._requests.put(None)

    def _deliver(self, number: int, result: object, error: str) -> None:
        if then := self._callbacks.pop(number, None):
            then(result, error)

    def run(self) -> None:
        up = False
        while True:
            try:
                request = self._requests.get(timeout=POLL if up else 0.01)
            except queue.Empty:
                request = ()
            if request is None:
                break
            try:
                if not up:
                    self._connect()
                    up = True
                    self.connected.emit()
                if request:
                    number, method, params = request
                    try:
                        result, error = self._client.call(method, **params), ""
                    except RecorderError as e:
                        result, error = None, str(e)
                    self._answered.emit(number, result, error)
                    request = ()
                self._poll()
            except Exception as e:
                if request:
                    self._answered.emit(request[0], None, str(e))
                up = False
                self.lost.emit(str(e))
                self.msleep(1000)
        if self._events:
            self._events.stop()
        self._client.close()

    def _connect(self) -> None:
        self._client.connect(self._sim)
        if self._events:
            self._events.stop()
        self._events = Subscription(self._client.events, self._called, ("instrument.call",))

    def _called(self, event: dict) -> None:
        if event["client"] != self._client.client:
            self.others.emit(event["client"], event["method"])

    def _poll(self) -> None:
        status = self._client.call("poll", timeout=15.0, **self._seen)
        self._seen = {"id": status["id"], "row": status["row"], "event": status["event"],
                      "sweep": status["state"]["sweep"]["number"], "point": status["point"]}
        self.status.emit(status)
