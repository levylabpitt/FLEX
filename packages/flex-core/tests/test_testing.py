"""The shared instrument contract check, on a good driver and on broken ones."""

import pytest

from flex.instrument import Numbers, SimulatedInstrument, limits, read
from flex.testing import check_driver_class, check_instrument


class Good(SimulatedInstrument):
    def __init__(self, name="good"):
        super().__init__(name)
        self.voltage = self.add_sim_parameter("voltage", unit="V", vals=Numbers(-1, 1))

    @limits(volts=(-1, 1))
    def ramp(self, volts: float) -> None:
        """Ramp to ``volts``."""
        self.voltage(volts)

    @read
    def measure(self) -> float:
        """The present reading."""
        return 0.5

    def safe(self) -> None:
        self.voltage(0.0)

    @classmethod
    def simulated(cls, name="good", **options):
        return cls(name)


class Undocumented(Good):
    def reset(self) -> None:
        self.voltage(0.0)


class Clashing(Good):
    def voltage_op(self) -> None:
        """Fine."""

    def __init__(self, name="clash"):
        super().__init__(name)
        self.add_sim_parameter("measure")


class Unplain(Good):
    def __init__(self, name="unplain"):
        super().__init__(name)
        self.add_parameter("thing", getter=lambda: object())


class NotANumber(Good):
    def __init__(self, name="nan"):
        super().__init__(name)
        self.add_parameter("reading", getter=lambda: float("nan"))


class BrokenRead(Good):
    def __init__(self, name="broken"):
        super().__init__(name)
        self.add_parameter("reading", getter=lambda: 1 / 0)


class UnsafeSafe(Good):
    def safe(self) -> None:
        raise RuntimeError("interlock open")


def test_a_good_driver_passes():
    check_driver_class(Good)
    check_instrument(Good("direct"))


def test_numpy_values_are_plain_data():
    np = pytest.importorskip("numpy")
    sim = Good()
    sim.add_parameter("trace", getter=lambda: np.arange(5.0))
    check_instrument(sim)


@pytest.mark.parametrize("cls, message", [
    (Undocumented, "operations without a docstring: reset"),
    (Clashing, "operations named like parameters: measure"),
    (Unplain, "parameter 'thing'|snapshot cannot be sent as JSON"),
    (NotANumber, "cannot be sent as JSON"),
    (BrokenRead, "reading failed for reading"),
    (UnsafeSafe, r"make_safe\(\) failed: .*interlock open"),
])
def test_broken_drivers_are_named(cls, message):
    with pytest.raises(AssertionError, match=message):
        check_instrument(cls())


def test_check_driver_class_closes_what_it_built():
    closed = []

    class Tracked(Good):
        def close(self):
            closed.append(self.name)

    check_driver_class(Tracked, "t")
    with pytest.raises(AssertionError):
        check_driver_class(type("Bad", (Tracked,), {"safe": UnsafeSafe.safe}), "b")
    assert closed == ["t", "b"]


def test_a_constructor_with_arguments_is_used_instead_of_the_simulation():
    class NeedsAddress(Good):
        def __init__(self, name="n", address=""):
            super().__init__(name)
            self.metadata["address"] = address

    check_driver_class(NeedsAddress, "n", address="tcp://x:1")
