"""PiezoScanner: piezo stage raster scanning on NI DSA cards (PXIe-4461) through NI-DAQmx.

The package is a desktop app (``flex-piezoscanner``) and a FLEX instrument
(``driver = "piezoscanner"`` in flex.toml; see :mod:`flex_piezoscanner.instrument`).
One of the two holds the hardware at a time: when FLEX holds it, the app offers
to release it from FLEX and gives it back when it closes.
"""

__version__ = "2.3.0"

#: How FLEX lists and starts this app (the ``flex.apps`` entry point).
APP = {
    "title": "PiezoScanner",
    "description": "Piezo stage raster scans, Z stacks, live scope, locate and optimize",
    "module": "flex_piezoscanner",  # started as `pythonw -m flex_piezoscanner`
    "guide": "guide.md",  # for AI agents: how to use the scanner (served by flex-mcp's guide)
    "instrument": "flex_piezoscanner.instrument.PiezoScanner",  # its instrument class, for the dashboard
}
