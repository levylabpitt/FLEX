"""The contract every FLEX instrument keeps, as one check its tests call.

A station, the dashboard and AI agents know an instrument only through what
it says about itself: its parameters, its operations, their limits, and its
snapshot. :func:`check_instrument` makes sure that description is complete
and can be sent over the wire, and that the safe state works::

    from flex.testing import check_driver_class

    def test_contract():
        check_driver_class(Acme4000)          # on Acme4000.simulated()

It does not need pytest: a broken contract raises :class:`AssertionError`
with a message naming what is wrong. Run it on a simulation or a fake
transport, never on real hardware: it reads every parameter and calls
``make_safe()``.
"""

from __future__ import annotations

import json
from typing import Any

from flex.instrument import Instrument

__all__ = ["check_driver_class", "check_instrument"]


def check_instrument(instrument: Instrument) -> None:
    """Check that ``instrument`` describes itself fully and can be made safe.

    - it has a name and ``idn()`` returns a dict;
    - every operation (``methods()``) has a docstring, and no operation has the
      name of a parameter;
    - parameter descriptions, operations with their limits, and the snapshot
      with every readable parameter read, are plain JSON (numbers, strings, lists,
      dicts and numpy arrays; no NaN, no other objects);
    - ``make_safe()`` runs without an error.
    """
    who = f"{type(instrument).__name__} '{getattr(instrument, 'name', '?')}'"
    _require(isinstance(instrument, Instrument), f"{who} is not a flex.instrument.Instrument")
    _require(isinstance(instrument.name, str) and instrument.name, f"{who} has no name")

    idn = instrument.idn()
    _require(isinstance(idn, dict), f"{who}: idn() returned {type(idn).__name__}, not a dict")

    operations = instrument.methods()
    undocumented = sorted(name for name, op in operations.items() if not op["doc"].strip())
    _require(not undocumented, f"{who}: operations without a docstring: {', '.join(undocumented)} "
             "(clients and AI agents only see the docstring)")
    clashes = sorted(set(operations) & set(instrument.parameters))
    _require(not clashes, f"{who}: operations named like parameters: {', '.join(clashes)}")

    _plain(f"{who}: operations", operations)
    for name, parameter in instrument.parameters.items():
        _plain(f"{who}: parameter '{name}'", parameter.describe())

    snapshot = instrument.snapshot(read=True)
    failed = {n: e["error"] for n, e in snapshot["parameters"].items() if "error" in e}
    _require(not failed, f"{who}: reading failed for "
             + "; ".join(f"{n}: {e}" for n, e in failed.items()))
    _plain(f"{who}: snapshot", snapshot)

    try:
        instrument.make_safe()
    except Exception as e:
        raise AssertionError(f"{who}: make_safe() failed: {e}") from e


def check_driver_class(cls: type[Instrument], name: str = "", **kwargs: Any) -> None:
    """Build ``cls`` and run :func:`check_instrument` on it, then close it.

    Without ``kwargs`` the driver's simulation is used (``cls.simulated(name)``);
    with them, ``cls(name, **kwargs)``, for a driver tested against a fake
    transport (a :class:`~flex.protocols.testing.FakeIFServer` address, say).
    """
    name = name or cls.__name__.lower()
    instrument = cls(name, **kwargs) if kwargs else cls.simulated(name)
    try:
        check_instrument(instrument)
    finally:
        instrument.close()


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _numpy(obj: Any) -> Any:
    """What the station server does with numpy values; anything else is not plain data."""
    if hasattr(obj, "tolist"):
        return obj.tolist()
    raise TypeError(f"{type(obj).__name__} is not plain data")


def _plain(what: str, value: Any) -> None:
    try:
        json.dumps(value, allow_nan=False, default=_numpy)
    except (TypeError, ValueError) as e:
        raise AssertionError(f"{what} cannot be sent as JSON: {e}") from None
