"""Finding the pulse shaper a FLEX station runs.

When FLEX runs the shaper, the station holds the SLM and the spectrometer, and
the app works on the station's :class:`~flex_pulse_shaper.instrument.PulseShaper`
instead of opening them itself: ``Rig(station.instruments[name])`` behaves as the
app's own shaper would, under the station's rules.
"""

from __future__ import annotations

from typing import Any

from flex.appkit import find_on_station

#: How this app is listed among the station's clients.
CLIENT = "Pulse shaper app"


def find_station_shaper(address: str = "", token: str | None = None) -> tuple[Any, str] | None:
    """This PC's FLEX station and the name of its pulse shaper, or None when FLEX is not
    running or has no pulse shaper. ``address``: another station, e.g. ``tcp://pc:29500``."""
    return find_on_station("flex_pulse_shaper.instrument.PulseShaper", address, token=token, client=CLIENT)
