"""FLEX v1 driver import paths, kept working on v2.

::

    from flex.inst.levylab.Lockin import Lockin     # a v1 script, unchanged
    lockin = Lockin()
    lockin.setAO_Amplitude(1, 0.01)

This package holds no drivers. Each ``flex.inst.<vendor>.<Module>`` is a
stand-in whose class is the v2 driver from flex-drivers, wrapped to accept
v1's constructor and method names (see :mod:`flex_drivers.v1`). New code
imports from ``flex_drivers`` directly.
"""

from __future__ import annotations

import sys
import types
from importlib import import_module

try:
    _v1 = import_module("flex_drivers.v1")
except ImportError as e:
    raise ImportError("flex.inst (FLEX v1 driver paths) needs the flex-drivers package") from e


def _stand_in(module: str, v1_name: str, ref: str, defaults) -> types.ModuleType:
    """A module whose one class is built on first use, so importing a path
    does not load every vendor's runtime."""
    mod = types.ModuleType(f"{__name__}.{module}", f"FLEX v1 path of {ref}.")

    def __getattr__(attr: str):
        if attr != v1_name:
            raise AttributeError(f"module '{mod.__name__}' has no attribute '{attr}'")
        cls = _v1.v1_class(v1_name, ref, defaults)
        setattr(mod, v1_name, cls)
        return cls

    mod.__getattr__ = __getattr__  # type: ignore[method-assign]
    return mod


def _register() -> None:
    this = sys.modules[__name__]
    for path, (v1_name, ref, defaults) in _v1.V1_MODULES.items():
        vendor, _, leaf = path.partition(".")
        package = sys.modules.get(f"{__name__}.{vendor}")
        if package is None:
            package = types.ModuleType(f"{__name__}.{vendor}", f"FLEX v1 {vendor} driver paths.")
            package.__path__ = []  # a package, so `import flex.inst.<vendor>.<Module>` resolves
            sys.modules[package.__name__] = package
            setattr(this, vendor, package)
        mod = _stand_in(path, v1_name, ref, defaults)
        sys.modules[mod.__name__] = mod
        setattr(package, leaf, mod)


_register()
