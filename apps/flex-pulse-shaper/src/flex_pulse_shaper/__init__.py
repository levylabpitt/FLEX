"""4f pulse shaper control: a Jenoptik SLM-S640d between gratings, an ASEQ spectrometer after.

The package works on its own (``flex-pulse-shaper``, the desktop app) and as a
FLEX instrument. The app opens the SLM and spectrometer and serves the shaper
to FLEX on port 29524 (``driver = "flex.remote"``; see :mod:`flex_pulse_shaper.serving`);
its window keeps working while FLEX runs. When FLEX opens the parts itself
(``driver = "pulse_shaper"``), the app works through the station instead.
"""

#: How FLEX lists and starts this app (the ``flex.apps`` entry point).
APP = {
    "title": "Pulse shaper",
    "description": "Spectrum, SLM, calibration and pulse shaping",
    "module": "flex_pulse_shaper",  # started as `pythonw -m flex_pulse_shaper`
    "guide": "guide.md",  # for AI agents: how to use the shaper (served by flex-mcp's guide)
    "instrument": "flex_pulse_shaper.instrument.PulseShaper",  # its instrument class, for the dashboard
    "port": 29524,  # where the app serves its shaper (flex.remote)
}
