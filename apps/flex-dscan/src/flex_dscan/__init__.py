"""d-scan pulse measurement and compression (Sphere Ultrafast Photonics).

The app (``flex-dscan``) opens the device with FLEX's driver (:mod:`flex_drivers.sphere.dscan`)
and serves it to FLEX on :data:`PORT`. :mod:`flex_dscan.procedures` is for run scripts.
"""

PORT = 29522  # events on the next one

#: How FLEX lists and starts this app (the ``flex.apps`` entry point).
APP = {
    "title": "d-scan",
    "description": "Pulse measurement and compression: spectra, wedges, d-scan traces and retrieval",
    "module": "flex_dscan",
    "guide": "guide.md",
    "icon": "icon.ico",
    "port": PORT,
}
