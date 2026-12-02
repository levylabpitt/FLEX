"""d-scan tab: the scan range, measuring and retrieving, the traces, the pulse, and saving."""

from __future__ import annotations

import json
import logging
from datetime import datetime

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QRectF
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
    add_legend,
    dspin,
    ispin,
    make_plot,
    muted,
    plots_and_controls,
    primary,
    side_panel,
)

from .. import paths
from ..procedures import compress, measure_pulse, summary, wait_for
from .session import Session

log = logging.getLogger("flex_dscan")
COLORMAP = pg.colormap.get("viridis")


def image_plot(title: str) -> tuple[pg.PlotWidget, pg.ImageItem]:
    pw = make_plot(title, "SHG wavelength (nm)", "Insertion (mm)", legend=False)
    image = pg.ImageItem()
    image.setColorMap(COLORMAP)
    pw.addItem(image)
    return pw, image


def show_trace(image: pg.ImageItem, trace: np.ndarray, wl: np.ndarray, positions: np.ndarray) -> None:
    """Trace[position][pixel] drawn with wavelength across and insertion up."""
    image.setImage(np.asarray(trace).T, autoLevels=True)
    dw = (wl[-1] - wl[0]) / max(len(wl) - 1, 1)
    dp = (positions[-1] - positions[0]) / max(len(positions) - 1, 1)
    image.setRect(QRectF(wl[0] - dw / 2, positions[0] - dp / 2, wl[-1] - wl[0] + dw, positions[-1] - positions[0] + dp))


class ScanTab(QWidget):
    def __init__(self, session: Session):
        super().__init__()
        self.session = session

        # -- plots
        self.meas_plot, self.meas_image = image_plot("Measured trace")
        self.ret_plot, self.ret_image = image_plot("Retrieved trace")
        self.spec_plot = make_plot("Spectrum", "Wavelength (nm)", "Intensity (norm.)")
        self.spec_meas = self.spec_plot.plot(pen=theme.pen("ref", 1.2), name="measured")
        self.spec_ret = self.spec_plot.plot(pen=theme.pen("live", 1.5), name="retrieved")
        self.phase_plot = make_plot("Spectral phase", "Wavelength (nm)", "Phase (rad)")
        self.phase = self.phase_plot.plot(pen=theme.pen("phase", 1.6), name="retrieved")
        self.phase_fit = self.phase_plot.plot(pen=theme.pen("target", 1.4, dash=True), name="fit")
        self.time_plot = make_plot("Pulse", "Time (fs)", "Intensity (norm.)")
        self.pulse = self.time_plot.plot(pen=theme.pen("live", 1.6), name="pulse")
        self.tl = self.time_plot.plot(pen=theme.pen("ref", 1.2, dash=True), name="transform limit")
        for pw in (self.spec_plot, self.phase_plot, self.time_plot):
            if pw.getPlotItem().legend is None:
                add_legend(pw)
        plots = QWidget()
        grid = QGridLayout(plots)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.addWidget(self.meas_plot, 0, 0)
        grid.addWidget(self.ret_plot, 0, 1)
        grid.addWidget(self.spec_plot, 1, 0)
        grid.addWidget(self.phase_plot, 1, 1)
        grid.addWidget(self.time_plot, 2, 0, 1, 2)

        # -- controls
        scan = QGroupBox("Scan range")
        sf = QFormLayout(scan)
        self.lo = dspin(-1000, 1000, 0.0, step=0.1, decimals=3, suffix="mm")
        self.hi = dspin(-1000, 1000, 1.0, step=0.1, decimals=3, suffix="mm")
        self.points = ispin(2, 2048, 128)
        full = QPushButton("Full range")
        full.clicked.connect(self._full_range)
        apply = QPushButton("Apply")
        apply.clicked.connect(self._apply_range)
        sf.addRow("From", self.lo)
        sf.addRow("To", self.hi)
        sf.addRow("Positions", self.points)
        row = QHBoxLayout()
        row.addWidget(full)
        row.addWidget(apply)
        sf.addRow(row)

        run = QGroupBox("Measure")
        rv = QVBoxLayout(run)
        self.iterations = ispin(10, 10_000, 500, step=50)
        it_row = QHBoxLayout()
        it_row.addWidget(QLabel("Retrieval iterations"))
        it_row.addWidget(self.iterations)
        rv.addLayout(it_row)
        self.measure_btn = primary(QPushButton("Measure and retrieve"))
        self.measure_btn.clicked.connect(self._measure_and_retrieve)
        self.scan_btn = QPushButton("Scan only")
        self.scan_btn.clicked.connect(self._scan_only)
        self.retrieve_btn = QPushButton("Retrieve again")
        self.retrieve_btn.clicked.connect(self._retrieve)
        self.compress_btn = QPushButton("Compress")
        self.compress_btn.setToolTip("Measure and retrieve, then move the wedges to the maximum SHG")
        self.compress_btn.clicked.connect(self._compress)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self._cancel)
        self.save_btn = QPushButton("Save")
        self.save_btn.clicked.connect(self._save)
        for row_buttons in ((self.measure_btn,), (self.scan_btn, self.retrieve_btn), (self.compress_btn, self.cancel_btn),
                            (self.save_btn,)):
            r = QHBoxLayout()
            for b in row_buttons:
                r.addWidget(b)
            rv.addLayout(r)

        results = QGroupBox("Pulse")
        self.form = QFormLayout(results)
        self.values: dict[str, QLabel] = {}
        for key in ("Duration (FWHM)", "Transform limit", "Ratio", "Relative peak power", "Retrieval error",
                    "Centre wavelength", "Max SHG at", "Reference insertion", "GDD", "TOD", "FOD"):
            label = QLabel("–")
            self.values[key] = label
            self.form.addRow(key, label)
        self.when = muted()
        self.form.addRow(self.when)

        controls = side_panel(scan, run, results)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(plots_and_controls(plots, controls))

        self._range_shown = None
        session.state_changed.connect(self._state)
        session.scan_result.connect(self._scan)
        session.retrieval_result.connect(self._retrieval)
        session.busy.connect(self._busy)

    # -- actions -----------------------------------------------------------------------------

    def _full_range(self) -> None:
        lo, hi = self.session.state.get("full_range_mm") or (self.lo.value(), self.hi.value())
        self.lo.setValue(lo)
        self.hi.setValue(hi)

    def _apply_range(self) -> None:
        lo, hi, n = self.lo.value(), self.hi.value(), self.points.value()
        self.session.run("Scan range", lambda ctx: self.session.dscan.set_scan(lo, hi, n))

    def _job(self, name: str, fn) -> None:
        def body(ctx):
            result = fn(ctx)
            self.session.fetch_results()
            return result

        self.session.run(name, body, on_done=self._report)

    def _measure_and_retrieve(self) -> None:
        n = self.iterations.value()
        self._job("Measure and retrieve", lambda ctx: measure_pulse(
            self.session.dscan, iterations=n, progress=ctx.progress, cancelled=lambda: ctx.cancelled))

    def _scan_only(self) -> None:
        def scan(ctx):
            self.session.dscan.start_scan()
            return wait_for(self.session.dscan, progress=ctx.progress, cancelled=lambda: ctx.cancelled)

        self._job("Scan", scan)

    def _retrieve(self) -> None:
        n = self.iterations.value()

        def retrieve(ctx):
            self.session.dscan.start_retrieval(n)
            return wait_for(self.session.dscan, progress=ctx.progress, cancelled=lambda: ctx.cancelled)

        self._job("Retrieve", retrieve)

    def _compress(self) -> None:
        n = self.iterations.value()
        self._job("Compress", lambda ctx: compress(
            self.session.dscan, iterations=n, progress=ctx.progress, cancelled=lambda: ctx.cancelled))

    def _cancel(self) -> None:
        self.session.cancel()
        if not self.session.worker.busy:  # a scan started elsewhere (a run): ask the device
            self.session.run("Cancel", lambda ctx: self.session.dscan.cancel())

    def _report(self, result) -> None:
        if isinstance(result, dict) and "pulse_width_fs" in result:
            moved = f"; wedges at {result['moved_to_mm']:.3f} mm" if "moved_to_mm" in result else ""
            log.info("Pulse %.1f fs (transform limit %.1f fs)%s", result["pulse_width_fs"] or float("nan"),
                     result["tl_pulse_width_fs"] or float("nan"), moved)

    def _save(self) -> None:
        scan, ret = self.session.last_scan, self.session.last_retrieval
        if scan is None:
            log.warning("Nothing to save: no scan yet")
            return
        stamp = datetime.now().strftime("%H%M%S")
        base = paths.session_dir() / f"dscan_{stamp}"
        arrays = {f"scan_{k}": v for k, v in scan.items() if isinstance(v, np.ndarray)}
        if ret is not None:
            arrays.update({f"retrieval_{k}": v for k, v in ret.items() if isinstance(v, np.ndarray)})
        np.savez_compressed(base.with_suffix(".npz"), **arrays)
        info = {"scan": scan.get("metadata"), "state": self.session.state,
                "pulse": summary(ret, scan) if ret is not None else None}
        base.with_suffix(".json").write_text(json.dumps(info, indent=2, default=str), encoding="utf-8")
        log.info("Saved %s (.npz, .json)", base.name)

    # -- updates -----------------------------------------------------------------------------

    def _busy(self, name: str, running: bool) -> None:
        for b in (self.measure_btn, self.scan_btn, self.retrieve_btn, self.compress_btn):
            b.setEnabled(not running)

    def _state(self, state: dict) -> None:
        scan = state.get("scan") or {}
        key = (scan.get("min_mm"), scan.get("max_mm"), scan.get("points"))
        if key != self._range_shown and not any(w.hasFocus() for w in (self.lo, self.hi, self.points)):
            lo, hi = state.get("full_range_mm") or (-1000, 1000)
            for w in (self.lo, self.hi):
                w.setRange(lo, hi)
            if None not in key:
                self.lo.setValue(key[0])
                self.hi.setValue(key[1])
                self.points.setValue(int(key[2]))
            self._range_shown = key
        task = state.get("task") or {}
        self.cancel_btn.setEnabled(task.get("status") == "running" or self.session.worker.busy)

    def _scan(self, scan: dict | None) -> None:
        if not scan:
            return
        if scan.get("trace") is not None:
            show_trace(self.meas_image, scan["trace"], scan["shg_wavelength_nm"], scan["positions_mm"])
        if scan.get("linear_spectrum") is not None:
            s = scan["linear_spectrum"]
            self.spec_meas.setData(scan["linear_wavelength_nm"], s / max(float(np.max(s)), 1e-12))
        stamp = (scan.get("metadata") or {}).get("timestamp")
        self.when.setText(f"Scan of {stamp}" if stamp else "")

    def _retrieval(self, ret: dict | None) -> None:
        if not ret:
            for v in self.values.values():
                v.setText("–")
            for curve in (self.spec_ret, self.phase, self.phase_fit, self.pulse, self.tl):
                curve.setData([], [])
            self.ret_image.clear()
            return
        scan = self.session.last_scan
        if ret.get("retrieved_trace") is not None and scan is not None:
            show_trace(self.ret_image, ret["retrieved_trace"], scan["shg_wavelength_nm"], scan["positions_mm"])
        wl = ret.get("linear_wavelength_nm")
        intensity = ret.get("spectrum_intensity")
        if wl is not None and intensity is not None:  # the retrieved spectrum, with or without a linear spectrometer
            self.spec_ret.setData(wl, intensity / max(float(np.max(intensity)), 1e-12))
            lit = intensity > 0.02 * float(np.max(intensity))
            self.phase.setData(wl[lit], ret["spectrum_phase"][lit])
            if ret.get("fitted_phase") is not None:
                self.phase_fit.setData(wl[lit], np.asarray(ret["fitted_phase"])[lit])
        t, pulse, tl = ret["time_fs"], ret["pulse"], ret["tl_pulse"]
        self.pulse.setData(t, pulse / max(float(np.max(pulse)), 1e-12))
        self.tl.setData(t, tl / max(float(np.max(tl)), 1e-12))
        s = summary(ret)
        width = s["pulse_width_fs"] or 0
        if width:
            self.time_plot.setXRange(-4 * width, 4 * width)

        def fmt(value, unit="", digits=1):
            return "–" if value is None else f"{value:.{digits}f}{(' ' + unit) if unit else ''}"

        terms = s["phase_fit"]["terms"]
        self.values["Duration (FWHM)"].setText(fmt(s["pulse_width_fs"], "fs"))
        self.values["Transform limit"].setText(fmt(s["tl_pulse_width_fs"], "fs"))
        self.values["Ratio"].setText(fmt(s["ratio_to_tl"], "× TL", 2))
        self.values["Relative peak power"].setText(fmt(s["relative_peak_power"], "", 2))
        self.values["Retrieval error"].setText(fmt(s["retrieval_error"], "", 4))
        self.values["Centre wavelength"].setText(fmt(s["center_wavelength_nm"], "nm"))
        self.values["Max SHG at"].setText(fmt(s["max_shg_position_mm"], "mm", 3))
        self.values["Reference insertion"].setText(fmt(s["reference_position_mm"], "mm", 3))
        for key, order in (("GDD", 2), ("TOD", 3), ("FOD", 4)):
            value = next((v for k, v in terms.items() if f"(fs^{order})" in k), None)
            self.values[key].setText(fmt(value, f"fs^{order}", 0))
