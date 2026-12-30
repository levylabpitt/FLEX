"""Records the Multichannel Lock-in's stream: lock-in vs time, with sweeps taken while it records.

The app (``flex-lockin-recorder``) records in a process of its own and serves the recorder to
FLEX on :data:`PORT`. :mod:`flex_lockin_recorder.procedures` is for run scripts, and
:class:`flex_lockin_recorder.recorder.Recorder` for scripts without the app.
"""

PORT = 29530  # events on the next one
TITLE = "Lock-in Recorder"

#: How FLEX lists and starts this app (the ``flex.apps`` entry point).
APP = {
    "title": TITLE,
    "description": "Lock-in vs time to TDMS, with sweeps and other instruments' values",
    "module": "flex_lockin_recorder",
    "guide": "guide.md",
    "icon": "icon.ico",
    "port": PORT,
}
