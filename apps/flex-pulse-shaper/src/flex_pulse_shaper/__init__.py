"""4f pulse shaper control: a Jenoptik SLM-S640d between gratings, an ASEQ spectrometer after.

The package works on its own (``flex-pulse-shaper``, the desktop app) and as a
FLEX instrument (``driver = "pulse_shaper"`` in flex.toml; see
:mod:`flex_pulse_shaper.instrument`). When FLEX runs the shaper, the app works
through the station instead of opening the instruments itself.
"""

#: How FLEX lists and starts this app (the ``flex.apps`` entry point).
APP = {
    "title": "Pulse shaper",
    "description": "Spectrum, SLM, calibration and pulse shaping",
    "module": "flex_pulse_shaper",  # started as `pythonw -m flex_pulse_shaper`
    "guide": "guide.md",  # for AI agents: how to use the shaper (served by flex-mcp's guide)
    "instrument": "flex_pulse_shaper.instrument.PulseShaper",  # its instrument class, for the dashboard
}
