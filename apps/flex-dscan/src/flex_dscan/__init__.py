"""d-scan pulse measurement and compression (Sphere Ultrafast Photonics), as a FLEX app.

The instrument is FLEX's driver (``driver = "sphere.dscan"``; see
:mod:`flex_drivers.sphere.dscan`), on Sphere's own ``dscanpy`` library. This
package adds the desktop app (``flex-dscan``), procedures for run scripts and
AI agents (:mod:`flex_dscan.procedures`), and a guide for agents. When FLEX
runs the d-scan, the app works through the station instead of opening the
device itself.
"""

#: How FLEX lists and starts this app (the ``flex.apps`` entry point).
APP = {
    "title": "d-scan",
    "description": "Pulse measurement and compression: spectra, wedges, d-scan traces and retrieval",
    "module": "flex_dscan",
    "guide": "guide.md",
    "instrument": "flex_drivers.sphere.dscan.DScan",  # its instrument class, for the dashboard
}
