"""Rules a driver declares about its methods.

Two questions are asked of every driver method, wherever the call comes from
(a notebook, a run, another PC):

* Does it change the instrument? ``@read`` and ``@write`` say so explicitly.
  Unmarked methods follow the naming convention in :func:`is_read`.
* Which argument values are allowed? ``@limits`` attaches a validator to
  named arguments; the call raises before anything reaches the hardware.

::

    class Source(VISAInstrument):
        @limits(volts=(-10, 10), mode=("CV", "CC"))
        def output(self, volts: float, mode: str = "CV") -> None: ...

        @read
        def measure(self) -> float: ...

A station's flex.toml can add limits of its own (``[instruments.<name>.limits]``);
see :meth:`flex.instrument.Instrument.apply_limits`.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import Any

from flex.instrument.parameter import Enum, Numbers

#: Unmarked methods whose name starts with one of these do not change the instrument.
READ_PREFIXES = ("get", "read", "is_", "has_", "idn", "help")

_ACCESS = "__flex_access__"
_LIMITS = "__flex_limits__"


def read(fn: Callable) -> Callable:
    """Mark a driver method as one that does not change the instrument."""
    setattr(fn, _ACCESS, "read")
    return fn


def write(fn: Callable) -> Callable:
    """Mark a driver method as one that changes the instrument (the default)."""
    setattr(fn, _ACCESS, "write")
    return fn


def local(fn: Callable) -> Callable:
    """Mark a public method as not an operation: it is for code that holds the
    instrument object (an app attaching hardware it opened itself, say) and a
    station never offers it to clients."""
    setattr(fn, _ACCESS, "local")
    return fn


def is_local(owner: Any, method: str) -> bool:
    return getattr(getattr(owner, method, None), _ACCESS, None) == "local"


def is_read(owner: Any, method: str) -> bool:
    """Whether ``owner.method`` leaves the instrument unchanged.

    An explicit ``@read``/``@write`` decides; otherwise the name does
    (:data:`READ_PREFIXES`). Anything else counts as a write.
    """
    access = getattr(getattr(owner, method, None), _ACCESS, None)
    if access is not None:
        return access == "read"
    return method.startswith(READ_PREFIXES)


def as_validator(spec: Any) -> Numbers | Enum:
    """Turn a limit written in a decorator or in flex.toml into a validator.

    * ``(min, max)`` — a number range; ``None`` leaves that side open
    * any other sequence — the allowed values
    * ``{"min": a, "max": b}`` / ``{"one_of": [...]}`` — the same, spelled out
    """
    if hasattr(spec, "validate"):
        return spec
    if isinstance(spec, dict):
        if "one_of" in spec:
            return Enum(*spec["one_of"])
        if spec.keys() <= {"min", "max"} and spec:
            return _range(spec.get("min"), spec.get("max"))
        raise ValueError(f"a limit table needs 'min'/'max' or 'one_of', got {spec!r}")
    if isinstance(spec, (list, tuple, set, frozenset)):
        values = list(spec)
        if len(values) == 2 and all(_is_bound(v) for v in values):
            return _range(*values)
        if values:
            return Enum(*values)
    raise ValueError(f"cannot read {spec!r} as a limit; use (min, max) or a list of allowed values")


def _is_bound(value: Any) -> bool:
    return value is None or (isinstance(value, (int, float)) and not isinstance(value, bool))


def _range(low: float | None, high: float | None) -> Numbers:
    low = float("-inf") if low is None else low
    high = float("inf") if high is None else high
    if low > high:
        raise ValueError(f"limit minimum {low} is above its maximum {high}")
    return Numbers(low, high)


def limits(**bounds: Any) -> Callable[[Callable], Callable]:
    """Restrict the values a method's arguments may take: ``@limits(volts=(-10, 10))``."""
    validators = {arg: as_validator(spec) for arg, spec in bounds.items()}

    def decorate(fn: Callable) -> Callable:
        return checked(fn, validators)

    return decorate


def checked(fn: Callable, validators: dict[str, Numbers | Enum]) -> Callable:
    """``fn`` wrapped so that the named arguments are validated before each call."""
    signature = inspect.signature(fn)
    unknown = set(validators) - set(signature.parameters)
    if unknown:
        name = getattr(fn, "__qualname__", repr(fn))
        raise ValueError(f"{name} has no argument {', '.join(sorted(unknown))}")

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        for arg, validator in validators.items():
            try:
                validator.validate(bound.arguments[arg])
            except (TypeError, ValueError) as e:
                raise type(e)(f"{fn.__name__}({arg}=...): {e}") from None
        return fn(*args, **kwargs)

    # limits stack: a station's limits are checked on top of the driver's own
    setattr(wrapper, _LIMITS, {**getattr(fn, _LIMITS, {}), **validators})
    return wrapper


def method_limits(fn: Callable) -> dict[str, dict]:
    """The limits attached to ``fn``, as plain data: ``{argument: {"min":…, "max":…}}``."""
    return {arg: v.describe() for arg, v in getattr(fn, _LIMITS, {}).items()}
