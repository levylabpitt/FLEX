"""A FLEX v1 script must run on v2 unchanged: import paths, constructors, method names."""

import warnings

import pytest

from flex.components import load_ref
from flex.protocols.testing import FakeIFServer
from flex_drivers.v1 import V1_MODULES, v1_class


@pytest.fixture
def lockin_app():
    with FakeIFServer({
        "setAO_Amplitude": "ok", "setAO": "ok", "getAO": [{"Y": [0.25]}],
        "getAOconfig": [{"Channel": 1, "Amplitude": 0.0}], "getState": "idle",
    }) as server:
        yield server


def test_every_v1_module_resolves_to_a_v2_driver():
    for path, (v1_name, ref, defaults) in V1_MODULES.items():
        base = load_ref(ref)
        cls = v1_class(v1_name, ref, defaults)
        assert issubclass(cls, base), path
        assert cls.__name__ == (v1_name if defaults is not None else base.__name__)


def test_v1_import_path_constructor_and_method_names(lockin_app):
    from flex.inst.levylab.Lockin import Lockin  # the v1 import
    from flex_drivers.levylab.lockin import Lockin as V2Lockin

    lockin = Lockin(lockin_app.address)  # v1: the address alone
    try:
        assert isinstance(lockin, V2Lockin) and lockin.name == "lockin"
        with pytest.warns(DeprecationWarning, match="set_ao_amplitude"):
            lockin.setAO_Amplitude(1, 0.01)
        assert lockin_app.requests[-1]["method"] == "setAO_Amplitude"
        assert lockin_app.requests[-1]["params"] == {"Channel": 1, "Amplitude": 0.01}
        assert lockin.getState() == "idle"
        assert lockin._send_command("getState") == {"result": "idle"}  # v1's raw call
        lockin.set_ao_amplitude(1, 0.02)  # the v2 name works on the same object
    finally:
        lockin.close()


def test_v1_names_whose_meaning_moved_keep_their_v1_meaning(lockin_app):
    from flex.inst.levylab.Lockin import Lockin

    lockin = Lockin(lockin_app.address)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            lockin.setAO([{"Channel": 1, "Amplitude": 0.1}])  # v1: the whole configuration
            assert lockin_app.requests[-1]["method"] == "setAO"
            assert lockin_app.requests[-1]["params"] == [{"Channel": 1, "Amplitude": 0.1}]
            assert lockin.getAOconfig() == [{"Channel": 1, "Amplitude": 0.0}]
            assert lockin.get_ao(1) == {"Channel": 1, "Amplitude": 0.0}  # v1: one channel's config
            assert lockin.getAO(1) == [{"Y": [0.25]}]  # v1: the AO waveform (wire getAO)
            assert lockin_app.requests[-1]["method"] == "getAO"
    finally:
        lockin.close()


def test_numbered_ppms_classes_are_one_driver_with_an_address():
    import inspect

    from flex.inst.levylab.PPMS2 import PPMS2
    from flex_drivers.levylab.ppms import PPMS

    assert issubclass(PPMS2, PPMS)
    with FakeIFServer({"getTemperature": 300.0}) as app:
        ppms = PPMS2(app.address)
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                assert ppms.getTemperature() == 300.0
        finally:
            ppms.close()
    assert V1_MODULES["levylab.PPMS2"][2] == {"address": "tcp://localhost:29172"}
    assert "address" in inspect.signature(PPMS).parameters


def test_an_unknown_name_is_still_an_attribute_error(lockin_app):
    from flex.inst.levylab.Lockin import Lockin

    lockin = Lockin(lockin_app.address)
    try:
        with pytest.raises(AttributeError, match="frobnicate"):
            lockin.frobnicate()
    finally:
        lockin.close()
    with pytest.raises(ImportError):
        from flex.inst.levylab.Lockin import NoSuchClass  # noqa: F401


def test_v1_experiment_calling_conventions(tmp_path, lockin_app):
    from flex.config import FlexConfig
    from flex.exp.experiment import Experiment  # the v1 import
    from flex.inst.levylab.Lockin import Lockin

    config = FlexConfig.model_validate({"data": {"root": str(tmp_path)}})
    exp = Experiment("jane.doe", notes="first cooldown", enable_cell_log=False, config=config)
    try:
        lockin = exp.init(Lockin, None, lockin_app.address)
        assert exp.instruments["Lockin"] is lockin
        with exp.new_measurement(notes="gate sweep") as m:
            m.add_row(v=0.1)
        assert m.rows == 1
    finally:
        exp.end()
        lockin.close()
