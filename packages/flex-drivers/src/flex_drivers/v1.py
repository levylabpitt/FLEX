"""FLEX v1 driver names, kept working on v2.

A v1 script imports ``flex.inst.levylab.Lockin.Lockin``, builds it with an
address alone, and calls ``setAO_Amplitude``. Each entry of :data:`V1_MODULES`
maps such a module to a v2 driver, and :func:`v1_class` wraps the driver so
the v1 spelling still works:

* **construction** takes v1's arguments (no instrument name first);
* **method names** in v1's camelCase resolve to the v2 method, with a
  one-time note naming the new spelling;
* ``_send_command`` returns the v1 ``{"result": ...}`` shape.

What is sent to the instrument is identical either way. One behaviour does
differ from v1 and is not hidden: an instrument error raises instead of
returning ``None``.
"""

from __future__ import annotations

import inspect
import warnings
from typing import Any

from flex.components import load_ref

_LEVYLAB = "flex_drivers.levylab"

#: v1 module (under ``flex.inst``) -> (v1 class name, v2 driver, constructor defaults).
#: Defaults of ``None`` mean the v1 class already had the v2 interface and is used as is.
V1_MODULES: dict[str, tuple[str, str, dict[str, Any] | None]] = {
    "levylab.Lockin": ("Lockin", f"{_LEVYLAB}.lockin:Lockin", {}),
    "levylab.Krohn_Hite_7008": ("Krohn_Hite_7008", f"{_LEVYLAB}.krohn_hite:KrohnHite7008", {}),
    "levylab.TransportServer": ("Transport", f"{_LEVYLAB}.transport_server:TransportServer", {}),
    "levylab.PPMS": ("PPMS", f"{_LEVYLAB}.ppms:PPMS", {}),
    "levylab.PPMS1": ("PPMS1", f"{_LEVYLAB}.ppms:PPMS", {"address": "tcp://localhost:29171"}),
    "levylab.PPMS2": ("PPMS2", f"{_LEVYLAB}.ppms:PPMS", {"address": "tcp://localhost:29172"}),
    "levylab.PPMS3": ("PPMS3", f"{_LEVYLAB}.ppms:PPMS", {"address": "tcp://localhost:29173"}),
    "levylab.PPMSW1": ("PPMSW1", f"{_LEVYLAB}.ppms:PPMS", {"address": "tcp://localhost:29175"}),
    "levylab.Opticool": ("Opticool", f"{_LEVYLAB}.opticool:Opticool", {}),
    "levylab.Cryostation": ("Cryostation", f"{_LEVYLAB}.cryostation:Cryostation", {}),
    "levylab.Oxford1820": ("Oxford1820", f"{_LEVYLAB}.oxford:Oxford1820", {}),
    "levylab.OxfordVRM": ("OxfordVRM", f"{_LEVYLAB}.oxford:OxfordVRM", {}),
    "levylab.TC_CF": ("TC_CF", f"{_LEVYLAB}.tc:TC_CF", {}),
    "levylab.TC_MNK": ("TC_MNK", f"{_LEVYLAB}.tc:TC_MNK", {}),
    "levylab.Xeryon": ("Xeryon", f"{_LEVYLAB}.xeryon:Xeryon", {}),
    "levylab.afm_litho": ("AFMLitho", f"{_LEVYLAB}.afm_litho:AFMLitho", None),
    "colby.ColbyPDL": ("ColbyPDL", "flex_drivers.colby.pdl:ColbyPDL", {}),
    "newport.ConexAGP": ("ConexAGPDriver", "flex_drivers.newport.conex_agp:ConexAGP", {}),
    "newport.NF8742": ("NF8742", "flex_drivers.newport.nf8742:NF8742", {}),
    "ophir.OphirNova": ("OphirNova2", "flex_drivers.ophir.nova:OphirNova", {}),
    "rotrics.DexArm": ("DexArm", "flex_drivers.rotrics.dexarm:DexArm", {}),
    "sphere.DScan": ("DScan", "flex_drivers.sphere.dscan:DScan", {}),
    "srs.SR7270": ("SR7270", "flex_drivers.srs.sr7270:SR7270", {}),
}

#: v1 names that do not reduce to the v2 name by spelling alone, per v2 driver class.
RENAMED: dict[str, dict[str, str]] = {
    "Lockin": {
        "setAO": "set_ao_configs",  # v1: the whole AO configuration list
        "getAOconfig": "get_ao_configs",
        "setREF": "set_ref_configs",
        "getREFconfig": "get_ref_configs",
        "set_ao": "update_ao_config",  # v1: change fields of one channel
        "get_ao": "get_ao_config",
    },
    "DexArm": {"dealy_ms": "delay_ms", "dealy_s": "delay_s"},  # v1's spelling
}

_noted: set[str] = set()


def _squash(name: str) -> str:
    """``setAO_Amplitude`` and ``set_ao_amplitude`` both become ``setaoamplitude``."""
    return name.replace("_", "").lower()


def v1_class(v1_name: str, ref: str, defaults: dict[str, Any] | None) -> type:
    """The v2 driver at ``ref``, accepting v1's constructor and method names."""
    base = load_ref(ref)
    if defaults is None:
        return base
    instrument_name = inspect.signature(base).parameters["name"].default
    renamed = RENAMED.get(base.__name__, {})
    by_spelling = {_squash(m): m for m in dir(base) if not m.startswith("_")}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        name = kwargs.pop("name", instrument_name)
        if not args:
            kwargs = {**defaults, **kwargs}
        base.__init__(self, name, *args, **kwargs)

    def __getattr__(self, attr: str) -> Any:  # reached only when the v2 lookup found nothing
        target = None if attr.startswith("_") else by_spelling.get(_squash(attr))
        if target is None:
            raise AttributeError(f"'{v1_name}' has no attribute '{attr}'")
        _note(f"{v1_name}.{attr}", f"{base.__name__}.{target}")
        # the v2 driver's own method: a v1 name defined above must not shadow it
        return getattr(base, target).__get__(self, type(self))

    def _send_command(self, cmd: str, params: Any = None, timeout: float | None = None) -> dict:
        """v1's raw call: the reply wrapped as ``{"result": ...}``."""
        return {"result": self.call(cmd, params, timeout=timeout)}

    def _set_zmq_timeout(self, timeout: float) -> None:
        self._timeout = timeout

    namespace: dict[str, Any] = {
        "__init__": __init__, "__getattr__": __getattr__, "__module__": __name__,
        "__doc__": f"{base.__name__} under its FLEX v1 name and calling conventions.",
        "_send_command": _send_command, "_set_zmq_timeout": _set_zmq_timeout,
    }
    for old, new in renamed.items():
        namespace[old] = _renamed(f"{v1_name}.{old}", base.__name__, new)
    return type(v1_name, (base,), namespace)


def _renamed(old: str, owner: str, new: str):
    def method(self, *args: Any, **kwargs: Any) -> Any:
        _note(old, f"{owner}.{new}")
        return getattr(self, new)(*args, **kwargs)

    method.__name__ = old.rpartition(".")[2]
    method.__doc__ = f"FLEX v1 name of :meth:`{new}`."
    return method


def _note(old: str, new: str) -> None:
    if old not in _noted:
        _noted.add(old)
        warnings.warn(f"{old} is the FLEX v1 name; in v2 it is {new}", DeprecationWarning, stacklevel=3)
