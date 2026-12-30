"""PiezoScanner: piezo stage raster scanning on NI DSA cards (PXIe-4461) through NI-DAQmx.

The app (``flex-piezoscanner``) owns the DAQ cards and serves the scanner to FLEX on :data:`PORT`.
"""

__version__ = "2.3.0"

PORT = 29520  # events on the next one

#: How FLEX lists and starts this app (the ``flex.apps`` entry point).
APP = {
    "title": "PiezoScanner",
    "description": "Piezo stage raster scans, Z stacks, live scope, locate and optimize",
    "module": "flex_piezoscanner",
    "guide": "guide.md",
    "icon": "icon.ico",
    "port": PORT,
}
