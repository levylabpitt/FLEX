"""How the device is connected, and the current, conductance and resistance that follow from it."""

from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np

#: current: the input of the current preamp. The lock-in divides its data by the input gains, so with the
#: preamp's V/A set there the data is in A.
#: plus, minus: the inputs of the voltage leads; no minus if one input has the difference.
#: excitation: the output that drives the device; none to find it by the frequency of the reference.
NOT_WIRED = {"current": None, "plus": None, "minus": None, "excitation": None, "reference": 1}
UNITS = {"I": "A", "V 4T": "V", "G 4T": "S", "R 4T": "Ω", "G 2T": "S", "R 2T": "Ω"}


def checked(wiring: dict) -> dict:
    """The wiring, complete. ValueError if it makes no sense."""
    if unknown := wiring.keys() - NOT_WIRED.keys():
        raise ValueError(f"unknown wiring: {', '.join(sorted(unknown))}")
    wiring = {**NOT_WIRED, **wiring}
    for name in ("current", "plus", "minus", "excitation", "reference"):
        number = wiring[name]
        if not (number is None and name != "reference") and (type(number) is not int or number < 1):
            raise ValueError(f"the wiring's {name} must be a channel number")
    if wiring["minus"] is not None and wiring["minus"] in (wiring["plus"], None):
        raise ValueError("the two voltage leads must be different inputs")
    if wiring["minus"] is not None and wiring["plus"] is None:
        raise ValueError("choose the V+ input too")
    return wiring


def with_excitation(wiring: dict, lockin: dict) -> dict:
    """The wiring with its excitation output found, if one output alone has the reference's frequency."""
    if wiring["excitation"] is not None:
        return wiring
    frequency = next((r["frequency"] for r in lockin.get("references", []) if r["number"] == wiring["reference"]), None)
    found = [o["number"] for o in lockin.get("outputs", []) if frequency is not None and o["amplitude"]
             and math.isclose(o["frequency"], frequency, rel_tol=1e-6)]
    return {**wiring, "excitation": found[0] if len(found) == 1 else None}


def amplitudes(lockin: dict) -> dict[str, float]:
    """The AC amplitude of each output, as columns."""
    return {f"AO{o['number']} AC": o["amplitude"] for o in lockin.get("outputs", [])}


def quantities(wiring: dict) -> list[str]:
    """What can be calculated."""
    current, leads = wiring["current"] is not None, wiring["plus"] is not None
    return [name for name in UNITS if (current or name == "V 4T") and (leads or "4T" not in name)]


def calculate(name: str, wiring: dict, get: Callable[[str], np.ndarray]) -> np.ndarray:
    """A quantity from the columns: I and V 4T from the DC levels, G and R from X. NaN where it has no
    value, empty if a column is missing."""
    def leads(kind: str, suffix: str = "") -> np.ndarray:
        plus = get(f"{kind}{wiring['plus']}{suffix}")
        if wiring["minus"] is None:
            return plus
        minus = get(f"{kind}{wiring['minus']}{suffix}")
        return plus - minus if plus.size == minus.size else np.empty(0)

    if name == "V 4T":
        return leads("AI")
    if name == "I":
        return get(f"AI{wiring['current']}")
    ref = f".Ref{wiring['reference']}" if wiring["reference"] != 1 else ""
    current = get(f"X{wiring['current']}{ref}")
    if name.endswith("4T"):
        voltage = leads("X", ref)
    elif wiring["excitation"] is None:
        return np.full(current.size, np.nan)
    else:
        voltage = get(f"AO{wiring['excitation']} AC")  # a peak value, as X is
    if current.size != voltage.size:
        return np.empty(0)
    over, under = (current, voltage) if name[0] == "G" else (voltage, current)
    return np.divide(over, under, out=np.full(over.size, np.nan), where=under != 0)
