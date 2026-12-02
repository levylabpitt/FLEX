"""Compressor tab: the glass wedges. Position, moves, speed, and the SHG of the last scan."""

from __future__ import annotations

import logging

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from flex.gui import theme
from flex.gui.widgets import (
    dspin,
    make_plot,
    muted,
    plots_and_controls,
    primary,
    side_panel,
    warn_label,
)

from .session import Session

log = logging.getLogger("flex_dscan")
JOGS = (-10.0, -1.0, -0.1, 0.1, 1.0, 10.0)


class CompressorTab(QWidget):
    def __init__(self, session: Session):
        super().__init__()
        self.session = session
        self.unit = "mm"

        self.plot = make_plot("SHG of the last scan", "Position (mm)", "Integrated SHG", legend=False)
        self.curve = self.plot.plot(pen=theme.pen("live", 1.5), symbol="o", symbolSize=4,
                                    symbolBrush=theme.COLOR["live"])
        self.here = pg.InfiniteLine(angle=90, pen=theme.pen("meas", 1.2, dash=True))
        self.best = pg.InfiniteLine(angle=90, pen=theme.pen("pred", 1.2))
        self.plot.addItem(self.here)
        self.plot.addItem(self.best)
        self.best.hide()

        position = QGroupBox("Position")
        pv = QVBoxLayout(position)
        self.position = QLabel("–")
        self.position.setStyleSheet("font-size: 22pt; font-weight: 600;")
        self.position.setAlignment(Qt.AlignCenter)
        self.range_label = muted()
        pv.addWidget(self.position)
        pv.addWidget(self.range_label)

        move = QGroupBox("Move")
        mv = QVBoxLayout(move)
        row = QHBoxLayout()
        self.target = dspin(-1000, 1000, 0.0, step=0.01, decimals=3, suffix="mm")
        go = primary(QPushButton("Move"))
        go.clicked.connect(lambda: self._move(self.target.value()))
        row.addWidget(self.target)
        row.addWidget(go)
        mv.addLayout(row)
        jogs = QGridLayout()
        for i, step in enumerate(JOGS):
            b = QPushButton(f"{step:+g}")
            b.clicked.connect(lambda _=False, s=step: self._jog(s))
            jogs.addWidget(b, 0, i)
        mv.addLayout(jogs)
        self.to_best = QPushButton("Go to the maximum SHG of the last scan")
        self.to_best.setEnabled(False)
        self.to_best.clicked.connect(self._go_best)
        mv.addWidget(self.to_best)

        speed = QGroupBox("Speed")
        sf = QFormLayout(speed)
        self.speed = dspin(0.0, 1000, 1.0, step=0.1, decimals=3, suffix="mm/s")
        apply = QPushButton("Apply")
        apply.clicked.connect(lambda: session.run("Set speed", lambda ctx: session.dscan.set_speed(self.speed.value())))
        row = QHBoxLayout()
        row.addWidget(self.speed)
        row.addWidget(apply)
        sf.addRow("Speed", row)

        sweep = QGroupBox("Sweep")
        wf = QFormLayout(sweep)
        self.sweep_from = dspin(-1000, 1000, 0.0, step=1, decimals=3, suffix="mm")
        self.sweep_to = dspin(-1000, 1000, 95.0, step=1, decimals=3, suffix="mm")
        self.sweep_speed = dspin(0.0, 1000, 1.0, step=0.1, decimals=4, suffix="mm/s")
        wf.addRow("From", self.sweep_from)
        wf.addRow("To", self.sweep_to)
        wf.addRow("Speed", self.sweep_speed)
        go_sweep = primary(QPushButton("Sweep"))
        go_sweep.clicked.connect(self._sweep)
        wf.addRow(go_sweep)
        wf.addRow(muted("Goes to From at full speed, then to To at this speed, for a signal "
                        "measured elsewhere. Run scripts can read it on the way."))

        self.shutter_note = warn_label()
        self.shutter_note.hide()

        controls = side_panel(position, self.shutter_note, move, speed, sweep)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(plots_and_controls(self.plot, controls))

        self._best_mm = None
        self._speed_shown = None
        session.state_changed.connect(self._state)
        session.scan_result.connect(self._scan)

    def _move(self, mm: float) -> None:
        # in the background, so a slow move never outlasts a call to the station
        self.session.run(f"Move to {mm:.3f} {self.unit}", lambda ctx: self.session.dscan.start_move(mm))

    def _sweep(self) -> None:
        from ..procedures import sweep

        a, b, v = self.sweep_from.value(), self.sweep_to.value(), self.sweep_speed.value()

        def job(ctx):
            result = sweep(self.session.dscan, a, b, v, progress=lambda f, m: ctx.progress(f, m),
                           cancelled=lambda: ctx.cancelled)
            log.info("Sweep %.3f -> %.3f mm at %.4g mm/s took %.1f s (%.1f s expected)",
                     a, b, v, result["duration_s"], result["expected_s"])

        self.session.run(f"Sweep {a:.2f} → {b:.2f} mm at {v:g} mm/s", job)

    def _jog(self, step: float) -> None:
        here = self.session.state.get("position_mm")
        if here is not None:
            self._move(round(here + step, 4))

    def _go_best(self) -> None:
        if self._best_mm is not None:
            self._move(self._best_mm)

    def _state(self, state: dict) -> None:
        self.unit = "mm of glass" if state.get("unit") == "insertion" else "mm (stage)"
        pos = state.get("position_mm")
        if pos is not None:
            self.position.setText(f"{pos:.3f} mm")
            self.here.setValue(pos)
        lo, hi = state.get("full_range_mm") or (None, None)
        if lo is not None:
            self.range_label.setText(f"Range {lo:.3f} to {hi:.3f} mm · {self.unit}")
            self.target.setRange(lo, hi)
            self.sweep_from.setRange(lo, hi)
            self.sweep_to.setRange(lo, hi)
        task = state.get("task") or {}
        if task.get("kind") == "move" and task.get("status") == "running" and task.get("target_mm") is not None:
            self.position.setText(f"→ {task['target_mm']:.3f} mm")
        shut = state.get("shutter") == "closed"
        self.shutter_note.setText("The shutter is closed: the stage is on the beam block. "
                                  "Open it (Live tab) to move or scan." if shut else "")
        self.shutter_note.setVisible(shut)
        speed = state.get("speed_mm_s")
        if speed is not None and speed != self._speed_shown and not self.speed.hasFocus():
            lo_s, hi_s = state.get("speed_range_mm_s") or (0.0, 1000.0)
            self.speed.setRange(lo_s, hi_s)
            self.sweep_speed.setRange(lo_s, hi_s)
            self.speed.setValue(speed)
            self._speed_shown = speed

    def _scan(self, scan: dict | None) -> None:
        if not scan or scan.get("trace") is None:
            return
        positions = np.asarray(scan["positions_mm"])
        energy = np.asarray(scan["trace"]).sum(axis=1)
        self.curve.setData(positions, energy)
        best = (scan.get("metadata") or {}).get("max_shg_position_mm")
        self._best_mm = float(best) if best is not None else float(positions[int(np.argmax(energy))])
        self.best.setValue(self._best_mm)
        self.best.show()
        self.to_best.setEnabled(True)
        self.to_best.setText(f"Go to the maximum SHG of the last scan ({self._best_mm:.3f} mm)")
