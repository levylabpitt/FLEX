"""PiezoScanner as a FLEX instrument: on its own, through a station, released and acquired."""

import time

import numpy as np
import pytest

from flex.appkit import flex_status
from flex.client import connect
from flex.config import FlexConfig
from flex.protocols import ZMQInstrumentError
from flex.server import StationServer
from flex.station import Station
from flex_piezoscanner import procedures
from flex_piezoscanner.core import HardwareBusy, HardwareLock
from flex_piezoscanner.core.config import AppConfig, load_position, save_position
from flex_piezoscanner.core.storage import load_scan
from flex_piezoscanner.instrument import PiezoScanner

CLASS = "flex_piezoscanner.instrument.PiezoScanner"


def wait(piezo, timeout=20.0):
    end = time.monotonic() + timeout
    while piezo.task()["status"] == "running":
        assert time.monotonic() < end, "operation did not finish"
        time.sleep(0.02)
    return piezo.task()


@pytest.fixture
def piezo(tmp_path):
    cfg = AppConfig()
    cfg.daq.simulate = True
    inst = PiezoScanner("piezo", app_config=cfg, realtime=False, data_dir=str(tmp_path))
    yield inst
    inst.close()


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
    cfg = AppConfig()
    cfg.daq.simulate = True
    paced = PiezoScanner("piezo", app_config=cfg, realtime=True, data_dir=str(tmp_path))
    try:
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
    finally:
        paced.close()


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
    assert values == [1, 2] and [s["path"].endswith(f"_gate_{v}.h5") for s, v in zip(series, (1, 2))] == [True, True]


# -- through a station ----------------------------------------------------------------


@pytest.fixture
def served(tmp_path):
    cfg = FlexConfig.model_validate({"instruments": {"piezo": {
        "driver": "piezoscanner", "simulate": True, "realtime": False, "data_dir": str(tmp_path)}}})
    station = Station.load(cfg)
    assert station.failed == {}
    server = StationServer(station)
    server.start()
    remote = connect(f"tcp://127.0.0.1:{server.port}", timeout=5.0)
    yield station, server, remote
    remote.close()
    server.stop()
    station.close()


def test_through_a_station(served):
    _, server, remote = served
    piezo = remote.piezo
    piezo.move(x=2.0, y=2.0)
    assert piezo.x() == 2.0
    task = procedures.scan(piezo, center=[2, 2], size=[0.5, 0.5], pixels=8, line_time=0.005)
    assert task["result"]["completed"]
    assert len(piezo.image(0)["rows"]) == 8
    assert flex_status(CLASS, f"tcp://127.0.0.1:{server.port}")["state"] == "held"


def test_released_and_acquired_through_the_station(served):
    station, server, remote = served
    address = f"tcp://127.0.0.1:{server.port}"
    remote.piezo.move(z=6.0)
    assert remote.release("piezo") == ["piezo"]
    assert flex_status(CLASS, address)["state"] == "released"
    with pytest.raises(ZMQInstrumentError, match="released from FLEX"):
        remote.piezo.position()
    remote.acquire("piezo")
    assert remote.piezo.state()["state"] in ("idle", "moving")


def test_the_hardware_has_one_owner(tmp_path):
    first = HardwareLock("the window", folder=str(tmp_path))
    first.acquire()
    second = HardwareLock("FLEX instrument 'piezo'", folder=str(tmp_path))
    with pytest.raises(HardwareBusy, match=r"in use by the window \(process \d+\)"):
        second.acquire()
    first.release()
    second.acquire()
    second.release()


def test_the_position_is_shared_between_owners(tmp_path):
    path = str(tmp_path / "position.json")
    save_position({"x": 1.5, "z": 4.0}, path)
    assert load_position(path) == {"x": 1.5, "z": 4.0}
    assert load_position(str(tmp_path / "missing.json")) == {}


# -- the app owns the cards and serves the scanner to FLEX (flex.remote) ----------------

@pytest.fixture
def engine():
    from flex_piezoscanner.core import open_rig
    from flex_piezoscanner.core.engine import Engine

    cfg = AppConfig()
    cfg.daq.simulate = True
    rig, _ = open_rig(cfg, realtime=False)
    eng = Engine(rig, cfg, {})
    eng.start()
    yield eng, cfg
    eng.stop()
    eng.shutdown()


def test_the_window_engine_is_served_to_flex(engine, tmp_path):
    """The served instrument follows the window's engine: FLEX's scans are its own tasks,
    the window's work is not, and a run's lease reaches the app's server."""
    from flex_piezoscanner.serving import serve

    eng, cfg = engine
    window_events = eng.events  # what the window's bridge reads, untouched by the instrument
    inst, server = serve(eng, cfg, port=None, data_dir=str(tmp_path))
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
        inst.close()
    assert eng.state == "idle" and eng._thread.is_alive()  # closing the instrument left the engine running


def _spec():
    from flex_piezoscanner.core.plans import ScanSpec

    return ScanSpec(fast_range=(4.5, 5.5), slow_range=(4.5, 5.5), n_fast=8, n_slow=4, line_time=0.01)


def wait_until(condition, timeout=10.0):
    end = time.monotonic() + timeout
    while not condition() and time.monotonic() < end:
        time.sleep(0.05)
    return condition()
