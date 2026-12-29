"""PiezoScanner as a FLEX instrument: on its own, and served to a station."""

import time
from contextlib import contextmanager

import numpy as np
import pytest

from flex.appkit import AppServer
from flex.client import connect
from flex.config import FlexConfig
from flex.server import StationServer
from flex.station import Station
from flex_piezoscanner import procedures
from flex_piezoscanner.core import Engine, HardwareBusy, HardwareLock
from flex_piezoscanner.core.config import AppConfig, load_position, save_position
from flex_piezoscanner.core.simrig import SimRig
from flex_piezoscanner.core.storage import load_scan
from flex_piezoscanner.instrument import PiezoScanner


def wait(piezo, timeout=20.0):
    end = time.monotonic() + timeout
    while piezo.task()["status"] == "running":
        assert time.monotonic() < end, "operation did not finish"
        time.sleep(0.02)
    return piezo.task()


@contextmanager
def running(tmp_path, realtime=False):
    """The scanner on a simulated engine, as the app builds it."""
    engine = Engine(SimRig(cfg := simulated_config(), realtime=realtime), cfg, {})
    engine.start()
    inst = PiezoScanner("piezo", engine, data_dir=str(tmp_path))
    yield inst
    inst.close()
    assert engine._thread.is_alive()  # the engine is the app's, not the instrument's
    engine.stop()
    engine.shutdown()


def simulated_config():
    cfg = AppConfig()
    cfg.daq.simulate = True
    return cfg


@pytest.fixture
def piezo(tmp_path):
    with running(tmp_path) as inst:
        yield inst


def test_moves_and_parameters(piezo):
    assert piezo.move(x=3.0, y=4.0) == {**piezo.position(), "x": 3.0, "y": 4.0}
    piezo.z(5.0)  # a parameter: Scan(sweep(piezo.z, ...)) works
    assert piezo.z() == 5.0 and piezo.position()["z"] == 5.0
    assert isinstance(piezo.ai_reflection(), float)
    with pytest.raises(ValueError, match="No axis 'aux'"):  # not wired by default
        piezo.move(aux=1.0)
    with pytest.raises(Exception, match="outside the safe"):
        piezo.move(x=50.0)


def test_a_scan_is_saved_like_the_apps(piezo):
    piezo.move(x=3.0, y=4.0)
    check = piezo.estimate(center=[3, 4], size=[1, 1], pixels=[32, 16], line_time=0.01)
    assert check["ok"] and check["seconds"] > 0 and check["pixel_v"] == [1 / 32, 1 / 16]
    piezo.start_scan(center=[3, 4], size=[1, 1], pixels=[32, 16], line_time=0.01, name="test")
    task = wait(piezo)
    assert task["status"] == "done" and task["result"] == {"completed": True, "lines": 16, "slices": 1}
    assert task["path"].endswith("_test.h5")
    saved = load_scan(task["path"])
    assert saved["completed"] and saved["images"].shape == (1, 1, 16, 32)
    image = piezo.image("Reflection")
    assert len(image["rows"]) == 16 and len(image["rows"][0]) == 32 and None not in image["rows"][0]
    np.testing.assert_allclose(saved["images"][0, 0], np.array(image["rows"]), rtol=1e-5)
    lines = piezo.lines(since=10)
    assert lines["next"] == 16 and len(lines["lines"]) == 6


def test_a_stack_and_its_checks(piezo):
    assert not piezo.estimate(center=[3, 4], size=[30, 1])["ok"]  # leaves the safe window
    with pytest.raises(ValueError, match="XY scan"):
        piezo.start_scan(plane="XZ", stack={"from": 4, "to": 6, "slices": 3})
    piezo.start_scan(center=[3, 4], size=[0.5, 0.5], pixels=8, line_time=0.005,
                     stack={"from": 4, "to": 6, "slices": 3})
    task = wait(piezo)
    assert task["result"]["slices"] == 3
    assert load_scan(task["path"])["stack_values"].tolist() == [4.0, 5.0, 6.0]


def test_locate_finds_the_focal_plane(piezo):
    piezo.move(x=3.0, y=4.0)
    piezo.start_locate("z", 0.0, 10.0, channel=0, mode="peak", duration=0.5)
    task = wait(piezo)
    assert task["status"] == "done" and abs(task["result"] - 5.0) < 0.2  # 40 µm at 8 µm/V
    assert [s["label"] for s in piezo.sweeps()] == ["Coarse", "Fine"]


def test_one_operation_at_a_time_and_stop(tmp_path):
    with running(tmp_path, realtime=True) as paced:
        paced.move(x=5.0, y=5.0)
        paced.start_scan(pixels=16, line_time=0.2)
        time.sleep(0.3)
        with pytest.raises(RuntimeError, match="the scanner is scanning"):
            paced.move(x=1.0)
        paced.stop()
        task = wait(paced)
        assert task["status"] == "stopped" and not load_scan(task["path"])["completed"]
        paced.start_scan(pixels=16, line_time=0.2)
        time.sleep(0.2)
        paced.safe()  # stops, and holds
        assert not paced.engine.busy


def test_a_scan_outside_the_safe_window_is_refused_at_once(piezo):
    with pytest.raises(ValueError, match="outside"):
        piezo.start_scan(center=[0, 0], size=[2.5, 2.5])  # around the corner of the travel
    assert piezo.task()["status"] == "idle"


def test_scope_and_inputs(piezo):
    time.sleep(0.1)
    scope = piezo.scope(seconds=0.2, points=50)
    assert scope["channels"] == ["Reflection", "X cmd", "Y cmd", "Z cmd"]
    assert len(scope["data"]) == 4 and 0 < len(scope["data"][0]) <= 50
    assert set(piezo.read_inputs()["Reflection"]) == {"mean", "std"}


def test_units(piezo):
    assert piezo.to_volts("x", 40.0) == 5.0 and piezo.to_position("x", 5.0) == 40.0  # PSJ: 8 µm/V
    assert piezo.info()["axes"]["x"]["unit"] == "µm"


def test_procedures(piezo):
    piezo.move(x=3.0, y=4.0)
    found = procedures.locate(piezo, "z", 0.0, 10.0, mode="peak", duration=0.5, go=True)
    assert abs(piezo.position()["z"] - found) < 1e-6
    values = []
    series = procedures.scan_series(piezo, values.append, [1, 2], center=[3, 4], size=[0.5, 0.5],
                                    pixels=8, line_time=0.005, name="gate")
    assert values == [1, 2] and [s["path"].endswith(f"_gate_{v}.h5") for s, v in zip(series, (1, 2), strict=False)] == [True, True]


def test_the_cards_have_one_owner(tmp_path):
    first, second = HardwareLock(str(tmp_path)), HardwareLock(str(tmp_path))
    first.acquire()
    with pytest.raises(HardwareBusy, match="already running"):
        second.acquire()
    first.release()
    second.acquire()
    second.release()


def test_the_position_is_remembered(tmp_path):
    path = str(tmp_path / "position.json")
    save_position({"x": 1.5, "z": 4.0}, path)
    assert load_position(path) == {"x": 1.5, "z": 4.0}
    assert load_position(str(tmp_path / "missing.json")) == {}


def test_served_to_flex(piezo):
    """FLEX's scans are its own tasks, the window's work is not, and a run's lease reaches
    the app's server."""
    eng, inst = piezo.engine, piezo
    window_events = eng.events  # what the window's bridge reads
    server = AppServer("PiezoScanner", {"piezo": inst}, None)
    st = Station.load(FlexConfig.model_validate(
        {"lab": {"station": "montana"},
         "instruments": {"piezo": {"driver": "flex.remote", "address": server.address}}}))
    main = StationServer(st, port=None, token="", monitor={})
    main.start()
    run = connect(f"tcp://127.0.0.1:{main.port}", client="run 8")
    try:
        eng.move(x=2.0).result(10)  # the window moves the stage: FLEX sees it, no task of its own
        assert wait_until(lambda: run.piezo.position()["x"] == 2.0)
        assert inst.task()["status"] == "idle"
        eng.scan(_spec()).result(20)  # the window's scan is not recorded as FLEX's
        assert inst.task()["kind"] is None and inst._scan is None

        run.request("leaseAcquire", holder="run 8", token="T", ttl=30)
        assert wait_until(lambda: server.lease() == "run 8 on FLEX station montana")
        run._auth["lease"] = "T"
        run.piezo.start_scan(center=[5, 5], size=[1, 1], pixels=16, line_time=0.01, name="flex")
        task = wait(run.piezo)
        assert task["status"] == "done" and task["path"].endswith("_flex.h5")
        seen = []
        while not window_events.empty():
            seen.append(type(window_events.get()).__name__)
        assert "ScanStartEvent" in seen and "LineEvent" in seen  # the window drew FLEX's scan too
        run.request("leaseRelease", token="T")
        assert wait_until(lambda: server.lease() is None)
    finally:
        run.close()
        main.stop()
        st.close()
        server.close()


def _spec():
    from flex_piezoscanner.core.plans import ScanSpec

    return ScanSpec(fast_range=(4.5, 5.5), slow_range=(4.5, 5.5), n_fast=8, n_slow=4, line_time=0.01)


def wait_until(condition, timeout=10.0):
    end = time.monotonic() + timeout
    while not condition() and time.monotonic() < end:
        time.sleep(0.05)
    return condition()
