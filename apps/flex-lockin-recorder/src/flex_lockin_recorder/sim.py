"""A simulated lock-in: its command port and its live stream, on this PC, for ``--sim`` and the tests.

Two inputs on a device of 1 kΩ: AI1 is the current at 1e-3 A/V, AI2 the voltage, both from AO1.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime
from typing import Any

import numpy as np
import zmq

FS, SAMPLES, FS_OUT = 130000.0, 10000, 33.557


class SimulatedLockin:
    def __init__(self) -> None:
        context = zmq.Context.instance()
        self._commands, self._publisher = context.socket(zmq.REP), context.socket(zmq.XPUB)
        for socket in (self._commands, self._publisher):
            socket.setsockopt(zmq.LINGER, 0)
        self.address = f"tcp://127.0.0.1:{self._commands.bind_to_random_port('tcp://127.0.0.1')}"
        self.port = self._publisher.bind_to_random_port("tcp://127.0.0.1")
        self.state, self.levels = "started", {1: 0.0, 2: 0.0}
        self.config: dict = {}
        self.sweep_t0 = 0.0
        self.stopped_at: float | None = None
        self.sweep_data: dict | None = None
        self.seq: dict[str, int] = {}
        self._noise = np.random.default_rng(0)
        self._stopping = threading.Event()
        self._threads = [threading.Thread(target=f, daemon=True) for f in (self._serve, self._publish)]
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        self._stopping.set()
        for thread in self._threads:
            thread.join()
        self._commands.close()
        self._publisher.close()

    # -- commands ----------------------------------------------------------

    def _serve(self) -> None:
        while not self._stopping.is_set():
            if self._commands.poll(20):
                request = self._commands.recv_json()
                self._commands.send_json({"jsonrpc": "2.0", "id": request["id"],
                                          "result": self.reply(request["method"], request["params"])})

    def reply(self, method: str, params: Any) -> Any:
        if method == "setSweep":
            self.config = params
        elif method == "setState":
            self._set_state(params["State"])
        return {
            "IDN": {"model": "Multichannel-Lockin", "firmware": "3.11 (simulated)"},
            "getState": self.state, "getFsOut": {"FsOut": FS_OUT}, "getSampling": {"Fs": FS, "#s": SAMPLES},
            "getAOconfig": [{"Enable?": True, "Channel": c, "Amplitude": 0.001 if c == 1 else 0.0, "Offset": level,
                             "Frequency": 13, "Phase": 0, "Function": "sine"} for c, level in self.levels.items()],
            "getREFconfig": [{"Enable?": True, "Channel": 1, "Frequency": 13, "Phase": 0, "TC": 0.3, "Roll-Off": 2}],
            "getSweepWaveforms": self.sweep_data,
        }.get(method, "ok")

    def _set_state(self, state: str) -> None:
        if state == "start":
            self.state = "started"
        elif state == "start sweep":
            self.stopped_at = None
            self.state, self.sweep_t0 = "sweeping", time.time() + self.config["initialWaitTime"]
        elif state == "stop sweep" and self.state == "sweeping":
            self.stopped_at = time.time()

    # -- stream ------------------------------------------------------------

    def send(self, topic: str, t0: float, data: Any, **header: Any) -> None:
        self.seq[topic] = self.seq.get(topic, -1) + 1
        binary = isinstance(data, np.ndarray)
        stamp = datetime.fromtimestamp(t0, UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        self._publisher.send_multipart([
            topic.encode(),
            json.dumps({"seq": self.seq[topic], "t0": stamp, "schemaVersion": 1,
                        "encoding": "f64le" if binary else "json", **header}).encode(),
            data.astype("<f8").tobytes() if binary else json.dumps(data).encode()])

    def _publish(self) -> None:
        t, sent = time.time(), "started"
        while not self._stopping.is_set():
            t += SAMPLES / FS
            time.sleep(max(0.0, t - time.time()))
            if self.state == "idle":
                continue
            if self.state != sent:
                sent = self.state
                self.send("state", t, {"state": sent})
            if sent == "sweeping" and t > self.sweep_t0:
                self.levels |= {c: float(v[-1]) for c, v in self._ramps(t - self.sweep_t0).items()}
            self.send("results", t, self.results())
            if sent == "sweeping" and (self.stopped_at or t > self.sweep_t0 + self.config["sweepTime"]):
                self.finish_sweep()

    def results(self) -> dict:
        ao = {c: np.full(3, level) for c, level in self.levels.items()}
        values = {f"AO{c}.Mean": level.tolist() for c, level in ao.items()}
        for kind, waveforms in self.measure(ao).items():
            for c, waveform in enumerate(waveforms, 1):
                values[f"AI{c}.Mean" if kind == "AI" else f"AI{c}.Ref1.{kind}"] = waveform.tolist()
        return {"Time Stamp": "", "Results (Dictionary)": [{"key": k, "value": v} for k, v in values.items()]}

    def measure(self, ao: dict[int, np.ndarray]) -> dict[str, list[np.ndarray]]:
        """AI, X and Y of both inputs at the given output levels."""
        size = ao[1].size

        def noisy(values: Any, scale: float) -> np.ndarray:
            return values + scale * self._noise.standard_normal(size)

        return {"AI": [noisy(ao[1] * 1e-3, 1e-9), noisy(ao[1], 1e-6)],
                "X": [noisy(1e-6, 1e-9), noisy(1e-3, 1e-6)], "Y": [noisy(0.0, 1e-9), noisy(0.0, 1e-6)]}

    def _ramps(self, until: float, dt: float | None = None) -> dict[int, np.ndarray]:
        """What each swept output did in the first ``until`` seconds: all of it, or its last value."""
        total = self.config["sweepTime"]
        at = np.arange(0.0, until, dt) if dt else np.array([until])
        part = np.clip(at / total, 0, 1)
        ramps = {}
        for ramp in self.config["sweepChannels"]:
            start, end, pattern = ramp["Start"], ramp["End"], ramp.get("Pattern", "")
            if pattern == "Table":
                ramps[ramp["Channel"]] = np.interp(part, np.linspace(0, 1, len(ramp["Table"])), ramp["Table"])
                continue
            shape = 1 - abs(2 * part - 1) if "\\" in pattern else part
            shape = (1 - np.cos(np.pi * shape)) / 2 if "Smooth" in pattern else shape
            ramps[ramp["Channel"]] = start + (end - start) * shape
        return ramps

    def finish_sweep(self) -> None:
        self.state, dt = "started", 1 / FS_OUT
        swept = min(self.stopped_at - self.sweep_t0 if self.stopped_at else np.inf, self.config["sweepTime"])
        ramps = self._ramps(max(swept, dt), dt)
        size = next(iter(ramps.values())).size
        ao = {c: np.full(size, level) for c, level in self.levels.items()} | ramps
        self.send_sweep({"AO": [ao[1], ao[2]], **self.measure(ao)}, dt)

    def send_sweep(self, groups: dict[str, list[np.ndarray]], dt: float) -> None:
        stamp = datetime.fromtimestamp(self.sweep_t0, UTC).isoformat()
        self.sweep_data = {k: [{"attributes": {}, "t0": stamp, "dt": dt, "Y": y.tolist()} for y in v]
                           for k, v in groups.items()}
        for kind, waveforms in groups.items():
            side = "ao" if kind == "AO" else "ai"
            ref = {"ref": 1} if kind in ("X", "Y") else {}
            self.send(f"sweep.{kind.lower()}", self.sweep_t0, np.array(waveforms), samples=waveforms[0].size, dt=dt,
                      channels=[{side: 1, **ref}, {side: 2, **ref}])
