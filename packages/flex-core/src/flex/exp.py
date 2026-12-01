"""FLEX v1 experiment import paths, kept working on v2.

``from flex.exp import Experiment``, ``from flex.exp.experiment import
Experiment`` and ``from flex.exp.CESession import CESession`` resolve to
flex-exp (see :mod:`flex_exp.v1`). New code writes ``from flex import
Experiment, CESession``.
"""

from __future__ import annotations

import sys
import types
from importlib import import_module

try:
    _v1 = import_module("flex_exp.v1")
    _CESession = import_module("flex_exp").CESession
except ImportError as e:
    raise ImportError("flex.exp (FLEX v1 experiment paths) needs the flex-exp package") from e

Experiment = _v1.Experiment
Measurement = _v1.Measurement
CESession = _CESession

__path__: list[str] = []  # lets `import flex.exp.experiment` resolve to the stand-ins below
for _name, _members in (("experiment", {"Experiment": Experiment, "Measurement": Measurement}),
                        ("CESession", {"CESession": CESession})):
    _module = types.ModuleType(f"{__name__}.{_name}", f"FLEX v1 path of flex_exp ({_name}).")
    _module.__dict__.update(_members)
    sys.modules[_module.__name__] = _module

__all__ = ["CESession", "Experiment", "Measurement"]
