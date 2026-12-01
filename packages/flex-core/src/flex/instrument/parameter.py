"""Parameters: named, unit-carrying get/set handles, and their validators."""

from __future__ import annotations

import math
import numbers
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from flex.instrument.base import Instrument


class Numbers:
    """Validate that a value is a number within [min, max]."""

    def __init__(self, min: float = -math.inf, max: float = math.inf):  # noqa: A002
        self.min, self.max = min, max

    def validate(self, value: Any) -> None:
        # numbers.Real admits numpy scalars (np.int64, np.float32) too
        if not isinstance(value, numbers.Real) or isinstance(value, bool):
            raise TypeError(f"expected a number, got {value!r}")
        if not (self.min <= value <= self.max):
            raise ValueError(f"{value} is outside [{self.min}, {self.max}]")

    def describe(self) -> dict[str, Any]:
        """Plain data for ``describe``; an open side is ``None`` (JSON has no infinity)."""
        return {"min": None if math.isinf(self.min) else self.min,
                "max": None if math.isinf(self.max) else self.max}

    def __repr__(self) -> str:
        return f"Numbers({self.min}, {self.max})"


class Enum:
    """Validate that a value is one of an allowed set."""

    def __init__(self, *values: Any):
        self.values = values

    def validate(self, value: Any) -> None:
        if value not in self.values:
            allowed = ", ".join(map(repr, self.values))
            raise ValueError(f"{value!r} is not one of: {allowed}")

    def describe(self) -> dict[str, Any]:
        return {"one_of": list(self.values)}

    def __repr__(self) -> str:
        return f"Enum{self.values!r}"


class Both:
    """Two validators that must both pass: a driver's limit and a station's on top."""

    def __init__(self, first: Any, second: Any):
        self.first, self.second = first, second

    def validate(self, value: Any) -> None:
        self.first.validate(value)
        self.second.validate(value)

    def describe(self) -> dict[str, Any]:
        """The tighter of the two where they can be combined, else the station's."""
        a, b = self.first.describe(), self.second.describe()
        if "one_of" in a or "one_of" in b:
            return b
        lows = [v for v in (a["min"], b["min"]) if v is not None]
        highs = [v for v in (a["max"], b["max"]) if v is not None]
        return {"min": max(lows, default=None), "max": min(highs, default=None)}

    def __repr__(self) -> str:
        return f"Both({self.first!r}, {self.second!r})"


class Parameter:
    """A named quantity of an instrument that can be read and/or written.

    Calling conventions::

        p()        # read
        p(value)   # write
        p.get() / p.set(value)
    """

    def __init__(
        self,
        name: str,
        *,
        instrument: Instrument | None = None,
        getter: Callable[[], Any] | None = None,
        setter: Callable[[Any], None] | None = None,
        unit: str = "",
        vals: Numbers | Enum | None = None,
        doc: str = "",
    ):
        self.name = name
        self.instrument = instrument
        self.unit = unit
        self.vals = vals
        self.__doc__ = doc
        self._getter = getter
        self._setter = setter
        self.cache: Any = None
        self.cache_time: float | None = None

    @property
    def full_name(self) -> str:
        return f"{self.instrument.name}.{self.name}" if self.instrument else self.name

    def limit(self, validator: Any) -> None:
        """Add a validator on top of the one the driver declared."""
        self.vals = validator if self.vals is None else Both(self.vals, validator)

    def describe(self) -> dict[str, Any]:
        """What a client needs to know to use this parameter."""
        return {
            "unit": self.unit,
            "gettable": self.gettable,
            "settable": self.settable,
            "limits": self.vals.describe() if self.vals is not None else None,
            "doc": self.__doc__ or "",
            "cache": self.cache,
        }

    @property
    def gettable(self) -> bool:
        return self._getter is not None

    @property
    def settable(self) -> bool:
        return self._setter is not None

    def get(self) -> Any:
        if self._getter is None:
            raise NotImplementedError(f"Parameter '{self.full_name}' is not readable")
        value = self._getter()
        self._record(value, "get")
        return value

    def set(self, value: Any) -> None:
        if self._setter is None:
            raise NotImplementedError(f"Parameter '{self.full_name}' is not writable")
        if self.vals is not None:
            self.vals.validate(value)
        self._setter(value)
        self._record(value, "set")
        if self.instrument is not None:
            self.instrument.log.debug("%s = %r %s", self.name, value, self.unit)

    def _record(self, value: Any, kind: str) -> None:
        self.cache = value
        self.cache_time = time.time()
        bus = self.instrument.events if self.instrument is not None else None
        if bus is not None:
            bus.emit("parameter.update", parameter=self.full_name, value=value,
                     unit=self.unit, ts=self.cache_time, kind=kind)

    def __call__(self, *value: Any) -> Any:
        if not value:
            return self.get()
        if len(value) == 1:
            return self.set(value[0])
        raise TypeError(f"Parameter takes 0 (get) or 1 (set) arguments, got {len(value)}")

    def __repr__(self) -> str:
        unit = f", unit={self.unit!r}" if self.unit else ""
        return f"Parameter({self.full_name!r}{unit})"
