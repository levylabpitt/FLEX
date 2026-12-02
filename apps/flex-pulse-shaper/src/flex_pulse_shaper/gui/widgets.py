"""Widgets of the shaper's window: FLEX's shared ones, plus the SLM stripe axis."""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg

from flex.gui.widgets import *  # noqa: F403
from flex.gui.widgets import add_legend, style_plot

from ..dualmask import N_PIXELS, PixelMap


class StripeAxis(pg.AxisItem):
    """Top axis showing SLM stripe numbers at their wavelengths (nm plots)."""

    def __init__(self, *a, **kw):
        super().__init__("top", *a, **kw)
        self.pixelmap: PixelMap | None = None
        self.setLabel("SLM stripe")

    def set_pixelmap(self, pm: PixelMap | None) -> None:
        self.pixelmap = pm
        self.picture = None
        self.update()

    def tickValues(self, minVal, maxVal, size):
        if self.pixelmap is None:
            return []
        swl = self.pixelmap.wavelength()
        stripes = np.arange(N_PIXELS)
        inside = stripes[(swl >= min(minVal, maxVal)) & (swl <= max(minVal, maxVal))]
        if inside.size < 2:
            return []
        span = inside.max() - inside.min()
        step = next((s for s in (5, 10, 20, 50, 100, 200) if span / s <= 10), 200)
        return [(1.0, [float(swl[j]) for j in inside if j % step == 0])]

    def tickStrings(self, values, scale, spacing):
        if self.pixelmap is None:
            return [""] * len(values)
        swl = self.pixelmap.wavelength()
        return [str(int(np.argmin(np.abs(swl - v)))) for v in values]


def stripe_plot(title: str = "", ylabel: str = "Counts", legend: bool = False) -> tuple[pg.PlotWidget, StripeAxis]:
    """Wavelength plot with a stripe-number top axis."""
    top = StripeAxis()
    pw = pg.PlotWidget(axisItems={"top": top})
    pw.showAxis("top")
    pw.setLabel("bottom", "Wavelength", units="nm")
    pw.getAxis("bottom").enableAutoSIPrefix(False)
    pw.setLabel("left", ylabel)
    style_plot(pw, title)
    if legend:
        add_legend(pw)
    return pw, top


