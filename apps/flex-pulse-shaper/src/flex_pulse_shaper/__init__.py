"""4f pulse shaper control: a Jenoptik SLM-S640d between gratings, an ASEQ spectrometer after.

The app (``flex-pulse-shaper``) opens both and serves the shaper to FLEX on :data:`PORT`.
"""

PORT = 29524  # events on the next one

#: How FLEX lists and starts this app (the ``flex.apps`` entry point).
APP = {
    "title": "Pulse shaper",
    "description": "Spectrum, SLM, calibration and pulse shaping",
    "module": "flex_pulse_shaper",
    "guide": "guide.md",
    "icon": "icon.ico",
    "port": PORT,
}
