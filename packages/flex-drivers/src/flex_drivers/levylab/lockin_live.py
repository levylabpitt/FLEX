"""A live view of the Multichannel Lock-in's stream (3.11+), in a window.

    python -m flex_drivers.levylab.lockin_live                 # buffers and a strip chart
    python -m flex_drivers.levylab.lockin_live --iv 1 1        # + I-V: AI1 against AO1
    python -m flex_drivers.levylab.lockin_live --host labpc    # a lock-in on another PC

The top plot is the latest AI buffer. The bottom one is each channel's mean over
time or, with ``--iv AI AO``, the I-V curve: an AI channel against an AO channel,
point by point as a sweep runs, each AI sample against the output at its time. The curve
starts over when a sweep starts, or with Clear. Only reads: it changes nothing on
the lock-in. Needs PySide6 and pyqtgraph (``flex-core[gui]``; the apps have them).
"""

from __future__ import annotations

import argparse
import time
from collections import deque

import numpy as np

from flex_drivers.levylab.lockin_stream import (
    STREAM_PORT,
    BlockPairer,
    LockinStream,
    StreamMessage,
    state_name,
)


class LiveData:
    """What the window shows, from the stream's messages; no Qt, so it can be tested."""

    def __init__(self, iv: tuple[int, int] | None = None, points: int = 20, history_s: float = 60):
        self.iv = iv
        self.points = points
        self.history_s = history_s
        self.buffer: dict[int, tuple[np.ndarray, np.ndarray]] = {}  # channel: (ms, values)
        self.strip: dict[int, deque] = {}  # channel: (s, mean)
        self.iv_x: list[float] = []
        self.iv_y: list[float] = []
        self.buffers = 0
        self.sweeps = 0
        self.state: str | None = None
        self._pairer = BlockPairer()
        self._start: float | None = None

    def add(self, message: StreamMessage) -> None:
        if message.topic == "state":
            state = state_name(message)
            if state == "sweeping" and self.state != "sweeping":
                self.clear_iv()
                self.sweeps += 1
            self.state = state
            return
        if self.iv is not None and (block := self._pairer.add(message)) is not None:
            try:
                x, y = block.iv(self.iv[0], self.iv[1], self.points)
            except KeyError:  # the channel is not in this block
                pass
            else:
                self.iv_x.extend(x.tolist())
                self.iv_y.extend(y.tolist())
        if message.topic != "waveforms.ai" or not isinstance(message.data, np.ndarray):
            return
        self.buffers += 1
        t0 = message.t0 if message.t0 is not None else message.received_at
        self._start = t0 if self._start is None else self._start
        ms = (message.dt or 0.0) * 1e3 * np.arange(message.data.shape[-1])
        now = t0 - self._start
        for i, ch in enumerate(message.channel_numbers):
            self.buffer[ch] = (ms, message.data[i])
            strip = self.strip.setdefault(ch, deque())
            strip.append((now, float(np.mean(message.data[i]))))
            while strip and strip[0][0] < now - self.history_s:
                strip.popleft()

    def clear_iv(self) -> None:
        self.iv_x.clear()
        self.iv_y.clear()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m flex_drivers.levylab.lockin_live",
                                 description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="localhost", help="the lock-in's PC (default: this one)")
    ap.add_argument("--port", type=int, default=STREAM_PORT)
    ap.add_argument("--iv", nargs=2, type=int, metavar=("AI", "AO"),
                    help="plot AI channel AI against AO channel AO, e.g. --iv 1 1")
    ap.add_argument("--points", type=int, default=20,
                    help="I-V points per buffer: each is the mean of that many samples")
    ap.add_argument("--history", type=float, default=60, help="seconds in the strip chart")
    args = ap.parse_args(argv)

    import pyqtgraph as pg
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import (
        QApplication,
        QHBoxLayout,
        QLabel,
        QPushButton,
        QVBoxLayout,
        QWidget,
    )

    address = f"tcp://{args.host}:{args.port}"
    data = LiveData(tuple(args.iv) if args.iv else None, args.points, args.history)
    topics = ["state", "waveforms.ai"] + (["waveforms.ao"] if args.iv else [])
    live = LockinStream(address, topics, timeout=0.0)

    app = QApplication([])
    window = QWidget()
    window.setWindowTitle(f"Lock-in live: {address}")
    status, clear = QLabel("waiting for data..."), QPushButton("Clear I-V")
    clear.setVisible(bool(args.iv))
    clear.clicked.connect(data.clear_iv)
    bar = QHBoxLayout()
    bar.addWidget(status, 1)
    bar.addWidget(clear)
    plots = pg.GraphicsLayoutWidget()
    layout = QVBoxLayout(window)
    layout.addLayout(bar)
    layout.addWidget(plots)

    top = plots.addPlot(title="Latest AI buffer", labels={"bottom": "time in buffer (ms)", "left": "V"})
    plots.nextRow()
    if args.iv:
        ai, ao = args.iv
        bottom = plots.addPlot(title=f"I-V: AI{ai} against AO{ao}",
                               labels={"bottom": f"AO{ao} (V)", "left": f"AI{ai} (V)"})
        iv_curve = bottom.plot(pen=None, symbol="o", symbolSize=4, symbolPen=None,
                               symbolBrush=pg.intColor(0, hues=8))
    else:
        bottom = plots.addPlot(title="Mean of each buffer", labels={"bottom": "time (s)", "left": "V"})
    for plot in (top, bottom):
        plot.addLegend()
        plot.showGrid(x=True, y=True, alpha=0.3)
    buffer_curves: dict = {}
    strip_curves: dict = {}
    started = time.monotonic()

    def update() -> None:
        while (message := live.receive(timeout=0)) is not None:
            data.add(message)
        for i, (ch, (ms, values)) in enumerate(sorted(data.buffer.items())):
            pen = pg.intColor(i, hues=8)
            if ch not in buffer_curves:
                buffer_curves[ch] = top.plot(pen=pen, name=f"AI{ch}")
                if not args.iv:
                    strip_curves[ch] = bottom.plot(pen=pen, name=f"AI{ch}")
            buffer_curves[ch].setData(ms, values)
            if not args.iv and data.strip[ch]:
                strip_curves[ch].setData(*zip(*data.strip[ch], strict=True))
        if args.iv:
            iv_curve.setData(data.iv_x, data.iv_y)
        rate = data.buffers / max(time.monotonic() - started, 1e-9)
        status.setText(f"{rate:.1f} buffers/s   missed {live.missed}   state {data.state or '?'}"
                       + (f"   I-V points {len(data.iv_x)}" if args.iv else ""))

    timer = QTimer()
    timer.timeout.connect(update)
    timer.start(30)
    window.resize(1000, 750)
    window.show()
    try:
        app.exec()
    finally:
        live.close()


if __name__ == "__main__":
    main()
