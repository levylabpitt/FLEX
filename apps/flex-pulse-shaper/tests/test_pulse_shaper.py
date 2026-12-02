"""The pulse shaper as a FLEX instrument, on the simulator: alone, in a station, and as the app sees it."""

import time

import numpy as np
import pytest

from flex.client import connect
from flex.config import FlexConfig
from flex.protocols import ZMQInstrumentError
from flex.server import StationServer
from flex.station import Station
from flex_pulse_shaper import paths
from flex_pulse_shaper.dualmask import N_PIXELS
from flex_pulse_shaper.instrument import PulseShaper
from flex_pulse_shaper.rig import Rig


@pytest.fixture(autouse=True)
def isolated_data(tmp_path, monkeypatch):
    """Every test gets its own FLEX data folder, so the lab's calibrations are never touched."""
    config = tmp_path / "flex.toml"
    config.write_text("[data]\n" + f'root = "{tmp_path.as_posix()}"\n', encoding="utf-8")
    monkeypatch.setenv("FLEX_CONFIG", str(config))
    paths.root.cache_clear()
    paths.calibration_dir.cache_clear()
    yield
    paths.root.cache_clear()
    paths.calibration_dir.cache_clear()


@pytest.fixture
def shaper():
    s = PulseShaper.simulated("shaper")
    yield s
    s.close()


def test_the_simulated_shaper_is_complete(shaper):
    assert shaper.sim and set(shaper.components) == {"slm", "spectrometer"}
    assert shaper.hw.pixelmap is not None and shaper.hw.cal is not None  # the shipped calibration
    wl, counts = np.asarray(shaper.wavelength()), np.asarray(shaper.spectrum(avg=2))
    assert wl.shape == counts.shape and counts.max() > 1000
    state = shaper.state()
    assert state["sim"] and len(state["levels_a"]) == N_PIXELS and len(state["temperatures"]) == 2


def test_operations_are_declared_with_their_limits(shaper):
    ops = shaper.methods()
    assert ops["spectrum"]["read"] and ops["state"]["read"] and ops["wavelength"]["read"]
    assert not ops["reference_hi"]["read"]  # it changes the SLM, even if briefly
    assert not ops["apply_phase"]["read"] and not ops["set_levels"]["read"]
    assert ops["set_mode"]["limits"] == {"mask": {"one_of": ["A", "B"]}}
    assert {"rig", "components"}.isdisjoint(ops)


def test_levels_are_checked_before_the_slm_is_touched(shaper):
    for bad in (5000, -1, [1] * 10, float("nan")):
        with pytest.raises(ValueError):
            shaper.set_levels(bad, 0)
    assert not shaper.hw.levels_a.any()
    shaper.set_levels(4095, list(range(N_PIXELS)))
    assert shaper.hw.levels_a[0] == 4095 and shaper.hw.levels_b[639] == 639


def test_apply_phase_shapes_the_spectrum_and_refuses_what_the_slm_cannot_show(shaper):
    out = shaper.apply_phase(gdd=500)
    assert out["max_phase_step"] > 0 and shaper.hw.levels_a.any()
    with pytest.raises(ValueError, match="more than pi"):
        shaper.apply_phase(gdd=5e6)


def test_shape_specs_without_formulas_only(shaper):
    out = shaper.apply_shape_spec({"band": [760, 860], "preset": "Gaussian", "params": {},
                                   "phase": {"gdd": 200}})
    assert isinstance(out["warnings"], list)
    with pytest.raises(ValueError, match="formulas"):
        shaper.apply_shape_spec({"band": [760, 860], "preset": "Flat", "phase": {"formula": "__import__('os')"}})


def test_calibrations_load_only_from_the_library(shaper, tmp_path):
    outside = tmp_path / "phase_LO.npz"
    outside.write_bytes((paths.defaults_dir() / "phase_LO.npz").read_bytes())
    with pytest.raises(PermissionError, match="only loaded from the calibration library"):
        shaper.load_calibration(phase=str(outside))
    files = shaper.load_calibration(pixelmap=str(paths.defaults_dir() / "pixelmap.json"))
    assert files["pixelmap"].endswith("pixelmap.json")


def test_safe_state_turns_the_slm_off(shaper):
    shaper.set_mode("A", True)
    shaper.set_levels(3000, 3000)
    shaper.safe()
    assert not shaper.hw.levels_a.any() and shaper.hw.high == {"A": False, "B": False}


def test_the_lab_calibration_folder_is_seeded_once_and_then_left_alone():
    folder = paths.calibration_dir()
    assert (folder / "pixelmap.json").exists() and (folder / "phase_LO.npz").exists()
    (folder / "pixelmap.json").write_text('{"coeffs": [900.0, -0.5]}', encoding="utf-8")
    paths.calibration_dir.cache_clear()
    assert "900.0" in (paths.calibration_dir() / "pixelmap.json").read_text(encoding="utf-8")


# -- in a station ----------------------------------------------------------------------


SIM_CONFIG = {"instruments": {"shaper": {"driver": "pulse_shaper", "simulate": True}}}


@pytest.fixture
def served():
    station = Station.load(FlexConfig.model_validate(SIM_CONFIG))
    server = StationServer(station)
    server.start()
    remote = connect(f"tcp://127.0.0.1:{server.port}", timeout=10.0)
    yield station, server, remote
    remote.close()
    server.stop()
    station.close()


def test_found_by_name_and_built_as_a_simulation(served):
    station, _, remote = served
    assert station.failed == {} and isinstance(station.shaper, PulseShaper) and station.shaper.sim
    assert remote.describe()["instruments"]["shaper"]["uses"] == {"slm": None, "spectrometer": None}


def test_the_app_works_through_the_station(served):
    """Rig on the station's shaper: what the desktop app uses when FLEX runs it."""
    station, _, remote = served
    rig = Rig(remote.shaper)
    assert rig.pixelmap is not None and rig.cal is not None
    s = rig.spectrum(2, settle=False)
    assert s.shape == rig.wavelength.shape and rig.per_stripe(s).shape == (N_PIXELS,)

    la, lb = rig.apply_shape(np.full(N_PIXELS, 0.8), np.zeros(N_PIXELS))
    assert (la == station.shaper.hw.levels_a).all()  # the station's shaper really did it
    rig.set_mode("B", True)
    assert station.shaper.hw.high["B"] is True
    rig.dark = s
    assert station.shaper.hw.dark is not None
    rig.dark = None
    rig.exposure_ms = 3.0
    assert station.shaper.hw.spec.exposure_ms == 3.0 and rig.exposure_ms == 3.0
    assert np.isfinite(rig.temperatures()[0]) and rig.state()["guid"] is not None
    ref = rig.reference_hi(1)
    assert ref.shape == s.shape and (rig.levels_a == 4095).all()


def test_the_routines_run_unchanged_through_the_station(served):
    from flex_pulse_shaper.rig import Context
    from flex_pulse_shaper.routines.shaping import run_shape
    from flex_pulse_shaper.shapes import ShapeSpec, design

    _, _, remote = served
    rig = Rig(remote.shaper)
    d = design(ShapeSpec(band=(760, 860), preset="Gaussian"), rig.pixelmap.wavelength())
    result = run_shape(rig, Context(on_progress=lambda f, m: None), d, iterations=1, avg=1)
    assert len(result.rms) == 2 and np.isfinite(result.rms[-1])


def test_while_a_run_holds_the_station_the_app_can_watch_but_not_change(served):
    _, _, remote = served
    rig = Rig(remote.shaper)
    remote._link.call("leaseAcquire", {"holder": "run-7", "token": "t", "ttl": 30})
    assert rig.spectrum(1).size > 0  # live spectrum goes on
    with pytest.raises(ZMQInstrumentError, match="in use by run-7"):
        rig.set_levels(100, 100)


def test_a_failed_run_leaves_the_slm_off(served):
    station, _, remote = served
    remote.shaper.set_levels([2000] * N_PIXELS, [2000] * N_PIXELS)
    remote.safe()
    deadline = time.monotonic() + 5
    while station.shaper.hw.levels_a.any() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not station.shaper.hw.levels_a.any()


def test_real_hardware_config_composes_from_the_two_drivers():
    """The real configuration: the shaper is built from the station's SLM and spectrometer."""
    from flex_drivers.aseq import ASEQSpectrometer
    from flex_drivers.jenoptik import JenoptikSLM

    assert PulseShaper.uses == {"slm": PulseShaper.uses["slm"], "spectrometer": PulseShaper.uses["spectrometer"]}
    for cls in (JenoptikSLM, ASEQSpectrometer):  # the drivers have everything the shaper needs
        needed = PulseShaper.uses["slm" if cls is JenoptikSLM else "spectrometer"]
        members = {m for m in dir(needed) if not m.startswith("_")}
        assert members <= set(dir(cls)), members - set(dir(cls))


# -- shaping from a description: what an AI agent is asked to do --------------------------


def _gaussian(centre, fwhm, span=40.0):
    import math

    wl = [centre - span + i for i in range(int(2 * span) + 1)]
    return wl, [math.exp(-4 * math.log(2) * (w - centre) ** 2 / fwhm ** 2) for w in wl]


def test_coverage_says_what_the_shaper_can_act_on(shaper):
    c = shaper.coverage()
    assert c["stripes"]["count"] == N_PIXELS and c["stripes"]["nm"][0] < 600 < 1000 < c["stripes"]["nm"][1]
    assert c["calibrated_nm"] == pytest.approx([742.3, 884.8], abs=0.5)  # the shipped calibration
    lo, hi = c["light_nm"]
    assert 650 < lo < 760 and 840 < hi < 950  # the simulated laser around 790 nm


def test_filter_out_everything_below_a_wavelength(shaper):
    from flex_pulse_shaper.procedures import apply_and_verify

    r = apply_and_verify(shaper, [400, 759.9, 760, 1200], [0, 0, 1, 1])
    assert r["rms_error"] < 0.06
    below = [row["measured"] for row in r["comparison"] if row["nm"] < 750]
    above = [row["measured"] for row in r["comparison"] if row["nm"] > 770]
    assert below and max(below) < 0.1  # the extinction (about 2 %), a little more near the calibrated edge
    assert above and min(above) > 0.95
    assert any("no light there" in w for w in r["applied"]["warnings"])  # below the laser's spectrum


def test_a_gaussian_transmission(shaper):
    from flex_pulse_shaper.procedures import apply_and_verify

    wl, T = _gaussian(800, 20)
    r = apply_and_verify(shaper, wl, T, outside=0, step_nm=5)
    assert r["rms_error"] < 0.1
    peak = max(r["comparison"], key=lambda row: row["measured"])
    assert 790 <= peak["nm"] <= 810 and peak["measured"] > 0.8
    far = [row["measured"] for row in r["comparison"] if abs(row["nm"] - 800) > 35]
    assert far and max(far) < 0.1


def test_a_request_where_there_is_no_light_is_reported(shaper):
    wl, T = _gaussian(600, 20)
    warnings = shaper.apply_transmission(wl, T, outside=0)["warnings"]
    assert any(w.startswith("nothing that passes") for w in warnings)
    wl, T = _gaussian(680, 20)
    warnings = shaper.apply_transmission(wl, T, outside=0)["warnings"]
    assert any(w.startswith("most of what passes") for w in warnings)


def test_transmission_requests_are_checked(shaper):
    for wl, T in (([700], [1]), ([700, 800], [0, 1.5]), ([700, 800], [0, float("nan")]), ([700, 800], [1])):
        with pytest.raises(ValueError):
            shaper.apply_transmission(wl, T)
    with pytest.raises(ValueError, match="more than pi"):
        shaper.apply_transmission([700, 900], [1, 1], gdd=5e6)


def test_measure_is_compact_and_json_safe(shaper):
    import json

    m = shaper.measure(step_nm=5)
    assert 10 < len(m["nm"]) < 100 and len(m["nm"]) == len(m["counts"])
    assert 700 < m["stats"]["peak_wl"] < 880 and len(m["stats"]["fwhm"]) == 3
    json.loads(json.dumps(m, allow_nan=False))


def test_an_agent_gets_the_shaper_guide():
    from flex.components import apps

    assert apps()["pulse-shaper"]["guide"] == "guide.md"
    from flex_mcp.bench import Bench

    text = Bench.guide()
    assert text.startswith("# Writing a FLEX run") and "# The pulse shaper" in text
    assert "apply_transmission" in text and "apply_and_verify" in text


# -- one code path: the same Rig on the instrument itself and on a station's -------------


def test_the_rig_works_the_same_on_the_shaper_itself(shaper):
    from flex_pulse_shaper.rig import Context, Rig
    from flex_pulse_shaper.routines.shaping import run_shape
    from flex_pulse_shaper.shapes import ShapeSpec, design

    rig = Rig(shaper)
    assert rig.has_spectrometer and rig.has_slm and rig.pixelmap is not None and rig.cal is not None
    d = design(ShapeSpec(band=(760, 860), preset="Gaussian"), rig.pixelmap.wavelength())
    result = run_shape(rig, Context(on_progress=lambda f, m: None), d, iterations=1, avg=1)
    assert len(result.rms) == 2 and (rig.levels_a == shaper.hw.levels_a).all()


def test_parts_can_be_attached_one_at_a_time_but_not_through_a_station():
    from flex_pulse_shaper.hardware import connect_slm, connect_spectrometer
    from flex_pulse_shaper.rig import Rig
    from flex_pulse_shaper.sim import SimWorld

    shaper = PulseShaper("shaper", sim=True)
    assert "attach" not in shaper.methods()  # for the program holding the object, not for clients
    rig = Rig(shaper)
    assert not rig.has_spectrometer and not rig.has_slm
    with pytest.raises(RuntimeError, match="no spectrometer connected"):
        shaper.spectrum()
    world = SimWorld()
    shaper.attach(spectrometer=connect_spectrometer(world))
    assert rig.refresh()["spectrometer"] and not rig.has_slm and rig.spectrum(1).size > 0
    shaper.attach(slm=connect_slm(world))
    rig.set_levels(100, 200)
    assert rig.refresh()["slm"] and (shaper.hw.levels_b == 200).all()
    shaper.attach(spectrometer=None)
    assert not rig.refresh()["spectrometer"]
    shaper.safe()


def test_a_program_on_another_pc_gets_the_calibration_through_the_station(served, monkeypatch):
    from pathlib import Path

    from flex_pulse_shaper.rig import Rig

    _, _, remote = served
    monkeypatch.setattr(Path, "is_file", lambda self: False)  # as if the station's files were elsewhere
    rig = Rig(remote.shaper)
    assert rig.cal is not None and rig.cal.phi_a.shape[0] == N_PIXELS
