"""The protocol-independent instrument base class."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any, ClassVar

from flex.instrument import rules
from flex.instrument.parameter import Enum, Numbers, Parameter
from flex.log import get_logger


class Instrument:
    """Base for every driver: name, log, parameters, limits, safe state, snapshot.
    Subclasses in ``flex.protocols`` add the connection.

    A *composite* instrument is built from other instruments instead of a
    connection, for example a pulse shaper from an SLM and a spectrometer. It
    declares the parts it needs in :attr:`uses`, receives them as keyword
    arguments, and registers them with :meth:`use`::

        class PulseShaper(Instrument):
            uses = {"slm": JenoptikSLM, "spectrometer": ASEQSpectrometer}

            def __init__(self, name="shaper", *, slm, spectrometer):
                super().__init__(name)
                self.use(slm=slm, spectrometer=spectrometer)

    In a station the parts come from flex.toml (``uses = {slm = "slm", ...}``)
    and belong to the composite: other clients can read them but not change
    them, and the composite is made safe before them.
    """

    #: Parts a composite instrument is built from: ``{slot: required type or None}``.
    uses: ClassVar[dict[str, type | None]] = {}

    def __init__(self, name: str, *, metadata: dict[str, Any] | None = None):
        self.name = name
        self.metadata = metadata or {}
        self.log = get_logger(f"inst.{name}")
        self.parameters: dict[str, Parameter] = {}
        self.events = None  # EventBus, attached by Station/Experiment
        #: the instruments this one is built from, by slot (see :meth:`use`)
        self.components: dict[str, Instrument] = {}
        self._safe_steps: list[tuple[str, Any]] = []  # from flex.toml, see apply_safe

    @classmethod
    def simulated(cls, name: str, **options: Any) -> Instrument:
        """A stand-in for this instrument with no hardware, for ``simulate = true``.

        The default is a generic :class:`~flex.instrument.SimulatedInstrument`.
        A driver or app that can do better (parameters with the real names, a
        model of the physics) overrides this. A composite builds its parts
        itself here: ``uses`` does not apply to a simulated composite.
        """
        from flex.instrument.simulated import SimulatedInstrument

        return SimulatedInstrument(name)

    def use(self, **components: Instrument | None) -> None:
        """Register the instruments this one is built from, checked against :attr:`uses`.
        A part given as None is absent for now (an app that connects its hardware
        one piece at a time); it must still be named."""
        declared = type(self).uses
        unknown = set(components) - set(declared) if declared else set()
        if unknown:
            raise TypeError(f"{type(self).__name__} uses no part named {', '.join(sorted(unknown))}")
        missing = set(declared) - set(components)
        if missing:
            raise TypeError(f"{type(self).__name__} needs {', '.join(sorted(missing))}")
        for slot, part in components.items():
            wanted = declared.get(slot)
            if part is not None and wanted is not None and not isinstance(part, wanted):
                raise TypeError(f"{type(self).__name__}.{slot} must be a {wanted.__name__}, "
                                f"got {type(part).__name__}")
        self.components = {slot: part for slot, part in components.items() if part is not None}

    # -- connection interface (protocol classes override what they support) --

    @property
    def address(self) -> str:
        return getattr(self, "_address", "")

    def idn(self) -> dict[str, str | None]:
        """Identification info. Protocol classes query the instrument."""
        return {"vendor": None, "model": type(self).__name__, "serial": None, "firmware": None}

    def close(self) -> None:
        """Release the connection. Safe to call more than once."""

    # -- parameters -----------------------------------------------------------

    def add_parameter(
        self,
        name: str,
        *,
        get_cmd: str | None = None,
        set_cmd: str | None = None,
        getter: Callable[[], Any] | None = None,
        setter: Callable[[Any], None] | None = None,
        get_parser: Callable[[str], Any] | None = None,
        unit: str = "",
        vals: Numbers | Enum | None = None,
        doc: str = "",
    ) -> Parameter:
        """Register a parameter, from command strings or Python callables.

        ``get_cmd``/``set_cmd`` are command templates sent through the
        instrument's ``query``/``write`` (``set_cmd`` is formatted with the
        value, e.g. ``"SOUR:VOLT {}"``). ``getter``/``setter`` are arbitrary
        callables for instruments whose methods already exist.
        """
        if name in self.parameters:
            raise ValueError(f"{self.name} already has a parameter '{name}'")

        if get_cmd is not None:
            if getter is not None:
                raise ValueError("give either get_cmd or getter, not both")
            query = getattr(self, "query", None)
            if not callable(query):
                raise TypeError(f"{type(self).__name__} has no query(); use getter= instead")
            parser = get_parser or (lambda s: s)

            def getter() -> Any:
                return parser(query(get_cmd))

        if set_cmd is not None:
            if setter is not None:
                raise ValueError("give either set_cmd or setter, not both")
            write = getattr(self, "write", None)
            if not callable(write):
                raise TypeError(f"{type(self).__name__} has no write(); use setter= instead")

            def setter(value: Any) -> None:
                write(set_cmd.format(value))

        parameter = Parameter(
            name, instrument=self, getter=getter, setter=setter, unit=unit, vals=vals, doc=doc
        )
        self.parameters[name] = parameter
        return parameter

    # -- methods ------------------------------------------------------------

    def methods(self) -> dict[str, dict[str, Any]]:
        """The driver's operations: signature, doc, whether each is a read, and
        argument limits. This is what ``describe`` sends to clients and the set
        of methods a station lets them call; the raw transport (``call``,
        ``query``, ``write``) is left out."""
        out: dict[str, dict[str, Any]] = {}
        for name, _ in inspect.getmembers(type(self), inspect.isfunction):
            if name.startswith("_") or name in _FRAMEWORK or rules.is_local(self, name):
                continue
            fn = getattr(self, name)
            try:
                signature = f"{name}{inspect.signature(fn)}"
            except (TypeError, ValueError):
                signature = name
            out[name] = {
                "signature": signature,
                "doc": inspect.getdoc(fn) or "",
                "read": rules.is_read(self, name),
                "limits": rules.method_limits(fn),
            }
        return out

    # -- station rules (from flex.toml) -------------------------------------

    def apply_limits(self, limits: dict[str, Any]) -> None:
        """Add a station's limits on top of the driver's own.

        Keys name a parameter (``gate``) or a method argument
        (``set_ao_amplitude.value``); values are ``[min, max]``, a list of
        allowed values, or a ``{min, max}`` / ``{one_of}`` table. An entry
        that names nothing on this instrument is an error: a misspelt limit
        must not load as no limit.
        """
        per_method: dict[str, dict[str, Any]] = {}
        for key, spec in limits.items():
            validator = rules.as_validator(spec)
            target, _, argument = key.partition(".")
            if not argument:
                if target not in self.parameters:
                    raise ValueError(f"limit '{key}': {self.name} has no parameter '{target}' "
                                     "(for a method, write 'method.argument')")
                self.parameters[target].limit(validator)
            else:
                self._own_method(target, f"limit '{key}'")
                per_method.setdefault(target, {})[argument] = validator
        for method, validators in per_method.items():
            setattr(self, method, rules.checked(getattr(self, method), validators))

    def apply_safe(self, steps: dict[str, Any]) -> None:
        """Record the station's safe state: ``{parameter: value}`` or
        ``{method: [arguments]}``, applied in order by :meth:`make_safe`."""
        for key in steps:
            if key not in self.parameters:
                self._own_method(key, f"safe step '{key}'")
            elif not self.parameters[key].settable:
                raise ValueError(f"safe step '{key}': parameter is not settable")
        self._safe_steps = list(steps.items())

    def _own_method(self, name: str, what: str) -> None:
        if name not in self.methods():
            raise ValueError(f"{what}: {self.name} has no parameter or method '{name}'")

    def safe(self) -> None:
        """Leave the instrument in a state that is safe unattended (outputs
        off, motion stopped). Drivers override this; the default does nothing."""

    def make_safe(self) -> None:
        """Apply the station's safe steps, then the driver's :meth:`safe`.

        Every step is attempted even if an earlier one fails; the failures are
        raised together afterwards.
        """
        failures: list[str] = []
        steps: list[tuple[str, Callable[[], Any]]] = []
        for key, value in self._safe_steps:
            if key in self.parameters:
                steps.append((key, lambda k=key, v=value: self.parameters[k].set(v)))
            else:
                args = value if isinstance(value, list) else [value]
                steps.append((key, lambda k=key, a=args: getattr(self, k)(*a)))
        steps.append(("safe()", self.safe))
        for label, step in steps:
            try:
                step()
            except Exception as e:
                failures.append(f"{label}: {e}")
        if failures:
            raise RuntimeError(f"{self.name} could not be made safe ({'; '.join(failures)})")
        self.log.info("made safe")

    # -- snapshot -----------------------------------------------------------

    def snapshot(self, *, read: bool = True) -> dict[str, Any]:
        """A JSON-friendly description of this instrument and (best-effort)
        its current parameter values."""
        params: dict[str, Any] = {}
        for name, p in self.parameters.items():
            entry: dict[str, Any] = {"unit": p.unit}
            if read and p.gettable:
                try:
                    entry["value"] = p.get()
                except Exception as e:
                    entry["error"] = str(e)
            params[name] = entry
        return {
            "name": self.name,
            "class": f"{type(self).__module__}.{type(self).__qualname__}",
            "address": self.address,
            "parameters": params,
            "metadata": self.metadata,
        }

    # -- lifecycle / display -------------------------------------------------

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def __repr__(self) -> str:
        address = f" @ {self.address}" if self.address else ""
        return f"<{type(self).__name__} '{self.name}'{address}>"

    def _repr_html_(self) -> str:
        from flex.display import instrument_html

        return instrument_html(self)


#: Public names that are not instrument operations and are never callable through a
#: station: the base class's bookkeeping, and the raw transport of the protocol bases
#: (a raw command would pass under every limit declared on the driver's methods).
_FRAMEWORK = (
    frozenset(name for name in vars(Instrument) if not name.startswith("_")) - {"idn"}
) | {"call", "query", "write", "read", "add_sim_parameter", "use", "simulated"}
