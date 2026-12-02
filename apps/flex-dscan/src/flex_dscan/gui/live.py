"""Live tab: both spectrometers, their settings, the dark and the shutter."""

from __future__ import annotations

import logging

import numpy as np
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from flex.gui import theme
from flex.gui.widgets import (
    dspin,
    ispin,
    make_plot,
    muted,
    plots_and_controls,
    side_panel,
    warn_label,
)

from .session import Session

log = logging.getLogger("flex_dscan")

NAMES = {"linear": "Linear spectrometer", "shg": "SHG spectrometer"}


def stats(wl: np.ndarray, s: np.ndarray) -> str:
    if s.size == 0 or not np.isfinite(s).any():
        return "–"
    peak = int(np.argmax(s))
    pos = np.clip(s, 0, None)
    centroid = float(np.sum(wl * pos) / max(pos.sum(), 1e-12))
    above = np.where(s >= 0.5 * s[peak])[0]
    fwhm = float(wl[above.max()] - wl[above.min()]) if above.size else float("nan")
    return f"peak {s[peak]:.0f} at {wl[peak]:.1f} nm · centroid {centroid:.1f} nm · FWHM {fwhm:.1f} nm"


class SpectrometerBox(QGroupBox):
    def __init__(self, session: Session, which: str):
        super().__init__(NAMES[which])
        self.session, self.which = session, which
        form = QFormLayout(self)
        self.integration = dspin(0.01, 60_000, 10, step=1, decimals=2, suffix="ms")
        self.averages = ispin(1, 1000, 1)
        apply = QPushButton("Apply")
        apply.clicked.connect(self._apply)
        row = QHBoxLayout()
        row.addWidget(self.integration)
        row.addWidget(apply)
        form.addRow("Integration", row)
        form.addRow("Averages", self.averages)
        self.info = muted()
        form.addRow(self.info)
        self._shown = None

    def _apply(self) -> None:
        ms, n = self.integration.value(), self.averages.value()
        self.session.run(f"{NAMES[self.which]}: settings",
                         lambda ctx: self.session.dscan.set_integration(self.which, ms, n))

    def refresh(self, state: dict) -> None:
        part = state.get(self.which) or {}
        key = (part.get("integration_ms"), part.get("averages"))
        if key != self._shown and not self.integration.hasFocus() and not self.averages.hasFocus():
            lo, hi = part.get("integration_range_ms") or (0.01, 60_000)
            self.integration.setRange(lo, hi)
            if part.get("integration_ms") is not None:
                self.integration.setValue(part["integration_ms"])
            if part.get("averages") is not None:
                self.averages.setValue(int(part["averages"]))
            self._shown = key
        rng = part.get("range_nm") or ["?", "?"]
        self.info.setText(f"{rng[0]:.0f}–{rng[1]:.0f} nm" if None not in rng and "?" not in rng else "")


class LiveTab(QWidget):
    def __init__(self, session: Session):
        super().__init__()
        self.session = session
        self.plots = {}
        self.curves = {}
        self.stat_labels = {}
        plots = QWidget()
        grid = QGridLayout(plots)
        grid.setContentsMargins(0, 0, 0, 0)
        for row, which in enumerate(("linear", "shg")):
            pw = make_plot(NAMES[which], "Wavelength (nm)", "Counts", legend=False)
            self.curves[which] = pw.plot(pen=theme.pen("live", 1.2))
            self.plots[which] = pw
            label = muted()
            self.stat_labels[which] = label
            grid.addWidget(pw, 2 * row, 0)
            grid.addWidget(label, 2 * row + 1, 0)

        self.boxes = {w: SpectrometerBox(session, w) for w in ("linear", "shg")}

        live = QGroupBox("View")
        v = QVBoxLayout(live)
        self.live = QCheckBox("Live spectra")
        self.live.setChecked(True)
        self.live.toggled.connect(self._toggle_live)
        v.addWidget(self.live)
        v.addWidget(muted("Spectra pause while a scan or retrieval runs."))

        dark = QGroupBox("Dark")
        d = QVBoxLayout(dark)
        self.dark_note = warn_label()
        measure_dark = QPushButton("Measure dark")
        measure_dark.setToolTip("With a shutter the d-scan blocks the beam itself for the dark; without one, block it first")
        measure_dark.clicked.connect(lambda: session.run("Measure dark", lambda ctx: session.dscan.measure_dark()))
        clear_dark = QPushButton("Clear dark")
        clear_dark.clicked.connect(lambda: session.run("Clear dark", lambda ctx: session.dscan.clear_dark()))
        row = QHBoxLayout()
        row.addWidget(measure_dark)
        row.addWidget(clear_dark)
        d.addLayout(row)
        d.addWidget(self.dark_note)

        shutter = QGroupBox("Shutter")
        s = QHBoxLayout(shutter)
        self.open_btn = QPushButton("Open")
        self.close_btn = QPushButton("Close")
        self.open_btn.clicked.connect(lambda: session.run("Open shutter", lambda ctx: session.dscan.open_shutter()))
        self.close_btn.clicked.connect(lambda: session.run("Close shutter", lambda ctx: session.dscan.close_shutter()))
        s.addWidget(self.open_btn)
        s.addWidget(self.close_btn)
        self.shutter_box = shutter

        controls = side_panel(live, self.boxes["linear"], self.boxes["shg"], dark, shutter)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(plots_and_controls(plots, controls))

        session.spectrum.connect(self._spectrum)
        session.state_changed.connect(self._state)

    def _toggle_live(self, on: bool) -> None:
        self.session.live = on

    def _spectrum(self, which: str, wl: np.ndarray, counts: np.ndarray) -> None:
        self.curves[which].setData(wl, counts)
        self.stat_labels[which].setText(stats(wl, counts))

    def _state(self, state: dict) -> None:
        has_linear = bool(state.get("has_linear", True))  # some d-scans have only the SHG spectrometer
        for w in (self.plots["linear"], self.stat_labels["linear"], self.boxes["linear"]):
            w.setVisible(has_linear)
        for which, box in self.boxes.items():
            if which == "shg" or has_linear:
                box.refresh(state)
        self.dark_note.setText("A dark is needed: the settings changed or none was measured."
                               if state.get("needs_dark") else ("Dark measured." if state.get("has_dark") else ""))
        shutter = state.get("shutter")
        self.shutter_box.setVisible(shutter is not None)
        self.open_btn.setEnabled(shutter == "closed")
        self.close_btn.setEnabled(shutter == "open")
