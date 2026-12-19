"""PiezoScanner: piezo stage raster scanning on NI DSA cards (PXIe-4461) through NI-DAQmx.

The app (``flex-piezoscanner``) owns the DAQ cards and serves the scanner to FLEX
on port 29520 (see :mod:`flex_piezoscanner.serving`), the way the LevyLab LabVIEW
apps serve theirs; FLEX lists it as ``driver = "flex.remote"``. The window keeps
working while FLEX runs, and shows what a run does. The instrument can also be
built directly (``driver = "piezoscanner"``) when no window is wanted.
"""

__version__ = "2.3.0"

#: How FLEX lists and starts this app (the ``flex.apps`` entry point).
APP = {
    "title": "PiezoScanner",
    "description": "Piezo stage raster scans, Z stacks, live scope, locate and optimize",
    "module": "flex_piezoscanner",  # started as `pythonw -m flex_piezoscanner`
    "guide": "guide.md",  # for AI agents: how to use the scanner (served by flex-mcp's guide)
    "instrument": "flex_piezoscanner.instrument.PiezoScanner",  # its instrument class, for the dashboard
    "port": 29520,  # where the app serves its instrument (flex.remote)
}
