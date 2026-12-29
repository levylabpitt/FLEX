import numpy as np
import pytest

from flex_lockin_recorder import wiring
from flex_lockin_recorder.gui.plots import Rows

COLUMNS = {"AI1": [0.1, 0.2], "AI2": [3.0, 4.0], "AI3": [1.0, 1.0], "X1": [1.0, 2.0], "X2": [0.5, 0.2], "X3": [0.1, 0.2],
           "X1.Ref2": [2.0, 4.0], "X2.Ref2": [1.0, 1.0], "X3.Ref2": [0.0, 0.0], "AO1 AC": [0.1, 0.2]}


def value(name, **changes):
    wired = wiring.checked({"current": 1, "plus": 2, "minus": 3, "excitation": 1, **changes})
    return wiring.calculate(name, wired, lambda column: np.array(COLUMNS.get(column, [])))


def test_quantities():
    nan = np.nan
    for name, expected in (("I", [0.1, 0.2]), ("V 4T", [2, 3]), ("G 4T", [1 / 0.4, nan]), ("R 4T", [0.4, 0]),
                           ("G 2T", [10, 10]), ("R 2T", [0.1, 0.1])):
        np.testing.assert_allclose(value(name), expected, rtol=1e-12, atol=1e-20)
    np.testing.assert_allclose(value("V 4T", minus=None), [3, 4])
    np.testing.assert_allclose(value("G 4T", reference=2), [2, 4])
    assert np.isnan(value("G 2T", excitation=None)).all()
    assert value("V 4T", plus=7).size == value("G 4T", minus=7).size == value("I", current=7).size == 0


def test_what_can_be_calculated():
    assert wiring.quantities(wiring.NOT_WIRED) == []
    assert wiring.quantities(wiring.checked({"current": 1})) == ["I", "G 2T", "R 2T"]
    assert wiring.quantities(wiring.checked({"plus": 2})) == ["V 4T"]


@pytest.mark.parametrize("wrong", [{"plus": 1, "minus": 1}, {"minus": 1}, {"sensitivity": 1e-6},
                                   {"current": "AI1"}, {"current": 0}, {"reference": None}, {"lead": 1}])
def test_wrong_wiring(wrong):
    with pytest.raises(ValueError):
        wiring.checked(wrong)


def test_excitation_is_the_output_at_the_reference():
    def found(*outputs, **wired):
        lockin = {"references": [{"number": 1, "frequency": 13}],
                  "outputs": [{"number": n, "frequency": f, "amplitude": a} for n, f, a in outputs]}
        return wiring.with_excitation(wiring.checked(wired), lockin)["excitation"]

    assert found((1, 13, 0.0), (2, 13, 0.1), (3, 7, 0.1)) == 2
    assert found((1, 13, 0.1), (2, 13, 0.1)) is None
    assert found((1, 13, 0.1), excitation=4) == 4
    assert wiring.with_excitation(wiring.NOT_WIRED, {})["excitation"] is None


def test_columns_are_listed_in_order():
    rows = Rows()
    rows.add({n: 0.0 for n in ("Time", "AO2", "X10", "AI1", "X2.Ref2", "Y1", "AO1 AC", "X2", "Temperature", "AO1")})
    assert rows.names() == ["Temperature", "X2", "X10", "X2.Ref2", "Y1", "AI1", "AO1", "AO2", "AO1 AC"]


def test_rows_calculate():
    rows = Rows()
    rows.wiring = wiring.checked({"current": 1, "plus": 2})
    rows.add({"Time": 0.0, "Temperature": 4.0, "AI1": 0.1, "AI2": 1.0})
    assert rows.names()[:5] == ["I", "V 4T", "G 4T", "R 4T", "G 2T"] and rows.unit("R 4T") == "Ω"
    np.testing.assert_allclose(rows.get("I"), [0.1])
    rows.add({"Time": 1.0, "I": 5.0})  # a parameter of that name goes first
    assert rows.names().count("I") == 1 and rows.get("I")[-1] == 5
