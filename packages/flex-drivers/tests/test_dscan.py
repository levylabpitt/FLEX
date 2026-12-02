"""The Sphere d-scan driver, on its simulation (Sphere's dscanpy is never needed here)."""

import json
import sys
import time

import numpy as np
import pytest

from flex.config import FlexConfig
from flex.server import StationServer
from flex.station import Station
from flex.testing import check_instrument
from flex_drivers.sphere import DScan, SimDScanDevice
from flex_drivers.sphere import dscan_sim as sim


@pytest.fixture
def dscan():
    d = DScan.simulated("dscan", unit="insertion", linear=True, time_scale=0.01)
    yield d
    d.close()


def wait_task(d, timeout=20.0):
    deadline = time.monotonic() + timeout
    while d.task()["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.02)
    return d.task()


def plain(value):
    json.dumps(value, allow_nan=False)
    return value


def test_the_contract(dscan):
    check_instrument(dscan)


def test_state_while_idle(dscan):
    st = plain(dscan.state())
    assert st["serial"] == "SIM-DSCAN" and st["connected"] and st["calibrated"]
    assert st["unit"] == "insertion" and st["full_range_mm"] == [0.0, 4.0]
    assert st["scan"] == {"min_mm": 0.0, "max_mm": 4.0, "points": 128}
    assert st["shutter"] == "open" and st["needs_dark"] and not st["has_dark"]
    assert st["linear"]["range_nm"] == [600.0, 1000.0] and st["shg"]["range_nm"] == [350.0, 480.0]
    assert st["task"] == {"id": 0, "kind": None, "status": "idle", "target_mm": None, "progress": 0.0, "elapsed_s": 0.0, "error": None}


def test_stage_unit_scales_positions():
    d = DScan.simulated("dscan", time_scale=0.01)
    try:
        assert d.state()["unit"] == "stage" and d.state()["full_range_mm"] == [0.0, 95.0]  # a d-Micro's
        d.move_to(47.5)
        assert d.parameters["position"].get() == pytest.approx(47.5)
        assert d._device._insertion == pytest.approx(2.0)
    finally:
        d.close()


def test_without_a_linear_spectrometer():
    d = DScan.simulated("dscan", time_scale=0.01)
    try:
        st = d.state()
        assert st["has_linear"] is False and st["linear"] is None and "linear_integration" not in d.parameters
        with pytest.raises(RuntimeError, match="no linear spectrometer"):
            d.spectrum("linear")
        assert len(d.spectrum("shg")["counts"]) == 1024
    finally:
        d.close()


def test_the_linear_spectrometer_is_detected():
    from flex_drivers.sphere.dscan_sim import SimDScanDevice

    assert DScan("a", device=SimDScanDevice(linear=False)).has_linear is False
    assert DScan("b", device=SimDScanDevice(linear=True)).has_linear is True


def test_moves_and_settings_are_checked(dscan):
    dscan.move_to(1.5)
    assert dscan.state()["position_mm"] == pytest.approx(1.5)
    for bad in (-0.1, 4.5):
        with pytest.raises(ValueError, match="outside the compressor's range"):
            dscan.move_to(bad)
    with pytest.raises(ValueError):
        dscan.set_speed(50)
    with pytest.raises(ValueError):
        dscan.set_scan(3.0, 1.0, 64)
    with pytest.raises(ValueError):
        dscan.set_scan(0.0, 4.0, 1)
    with pytest.raises(ValueError):
        dscan.set_integration("shg", ms=1e6)
    with pytest.raises(ValueError):
        dscan.set_integration("camera", ms=10)
    dscan.set_integration("linear", ms=20, averages=3)
    st = dscan.state()
    assert st["linear"]["integration_ms"] == 20 and st["linear"]["averages"] == 3 and st["needs_dark"]
    dscan.measure_dark()
    assert dscan.state()["has_dark"] and not dscan.state()["needs_dark"]
    dscan.set_retrieval_range("shg", 370, 430)
    assert dscan.state()["shg"]["retrieval_range_nm"] == [370.0, 430.0]


def test_spectra(dscan):
    s = plain(dscan.spectrum("linear"))
    wl, counts = np.array(s["wavelength_nm"]), np.array(s["counts"])
    assert wl.size == counts.size == 1024
    assert 780 < wl[np.argmax(counts)] < 820  # the pulse at 800 nm
    shg = dscan.spectrum("shg")
    assert 380 < np.array(shg["wavelength_nm"])[np.argmax(shg["counts"])] < 420
    dscan.close_shutter()
    assert max(dscan.spectrum("linear")["counts"]) < sim.SimDScanDevice.DARK + 100  # only the dark
    dscan.open_shutter()


def test_scan_then_retrieval_finds_the_pulse(dscan):
    dscan.measure_dark()
    started = dscan.start_scan()
    assert started["kind"] == "scan" and started["status"] in ("running", "done")
    st = dscan.state()  # while scanning: cached values, no device access
    assert st["task"]["kind"] == "scan"
    assert wait_task(dscan)["status"] == "done"

    scan = plain(dscan.scan_result())
    assert len(scan["positions_mm"]) == 128 and "trace" not in scan
    trace = np.array(plain(dscan.scan_result(include_trace=True))["trace"])
    assert trace.shape == (128, 1024)
    best = scan["metadata"]["max_shg_position_mm"]
    assert 1.5 < best < 2.5 and scan["metadata"]["timestamp"].startswith("20")

    dscan.start_retrieval(500)
    assert wait_task(dscan)["status"] == "done"
    ret = plain(dscan.retrieval_result())
    reference = ret["reference_position_mm"]
    truth = sim.pulse_width_fs(reference)
    assert ret["metadata"]["pulse_width_fs"] == pytest.approx(truth, rel=0.05)
    assert ret["metadata"]["tl_pulse_width_fs"] == pytest.approx(sim.tl_pulse_width_fs(), rel=0.02)
    gdd = ret["phase_fit"]["coefficients"][2]
    assert gdd == pytest.approx(sim.residual_gdd_fs2(reference), abs=15)
    assert len(ret["time_fs"]) == len(ret["pulse"]) == len(ret["tl_pulse"])
    traces = plain(dscan.retrieval_result(include_traces=True))
    assert np.array(traces["measured_trace"]).shape == np.array(traces["retrieved_trace"]).shape


def test_operations_are_refused_while_a_scan_runs(dscan):
    dscan.set_scan(0.0, 4.0, 400)
    dscan.start_scan()
    try:
        for call in (lambda: dscan.move_to(1.0), lambda: dscan.spectrum(), dscan.start_scan,
                     lambda: dscan.set_integration("shg", ms=5)):
            with pytest.raises(RuntimeError, match="a scan is running"):
                call()
        assert dscan.parameters["position"].get() == dscan.state()["position_mm"]  # cached, not read
    finally:
        dscan.cancel()
        wait_task(dscan)


def test_cancel_mid_scan(dscan):
    dscan.set_scan(0.0, 4.0, 600)
    dscan.start_scan()
    time.sleep(0.1)
    dscan.cancel()
    task = wait_task(dscan)
    assert task["status"] == "cancelled" and dscan.scan_result() is None
    dscan.move_to(1.0)  # the device is free again


def test_a_cancelled_retrieval_is_discarded(dscan):
    dscan.start_scan()
    wait_task(dscan)
    dscan.start_retrieval(2500)  # 0.5 s in the simulation
    dscan.cancel()
    assert wait_task(dscan)["status"] == "cancelled" and dscan.retrieval_result() is None
    with pytest.raises(RuntimeError, match="no scan"):
        DScan.simulated("other", time_scale=0.01).start_retrieval()


def test_safe_stops_a_scan_and_closes_the_shutter(dscan):
    dscan.set_scan(0.0, 4.0, 600)
    dscan.move_to(1.2)
    dscan.start_scan()
    time.sleep(0.05)
    dscan.make_safe()
    st = dscan.state()
    assert st["task"]["status"] == "cancelled" and st["shutter"] == "closed"


def test_a_closed_shutter_refuses_moves_and_scans_until_opened(dscan):
    dscan.move_to(1.0)
    dscan.close_shutter()
    for call in (lambda: dscan.move_to(2.0), lambda: dscan.start_move(2.0), dscan.start_scan,
                 lambda: dscan.set_scan(0.5, 1.5, 10)):
        with pytest.raises(RuntimeError, match="shutter is closed"):
            call()
    dscan.measure_dark()  # allowed with the shutter closed
    dscan.open_shutter()
    assert dscan.state()["position_mm"] == pytest.approx(1.0)  # back where it was
    dscan.move_to(2.0)


def test_a_move_in_the_background_takes_the_time_its_speed_gives():
    d = DScan.simulated("dscan", time_scale=0.05)  # stage mm
    try:
        d.set_speed(4.0)
        started = time.monotonic()
        task = d.start_move(40.0)
        assert task["kind"] == "move" and task["status"] == "running" and task["target_mm"] == 40.0
        with pytest.raises(RuntimeError, match="a move is running"):
            d.move_to(10.0)
        done = wait_task(d)
        assert done["status"] == "done" and d.state()["position_mm"] == pytest.approx(40.0, abs=1e-3)
        took = time.monotonic() - started
        assert 0.3 < took < 2.0  # 40 mm at 4 mm/s is 10 s, times 0.05
    finally:
        d.close()


def test_speed_is_in_the_chosen_unit():
    stage = DScan.simulated("a", time_scale=0.01).state()
    glass = DScan.simulated("b", unit="insertion", time_scale=0.01).state()
    assert stage["speed_range_mm_s"][1] == pytest.approx(4.1675, abs=1e-3)
    assert glass["speed_range_mm_s"][1] == pytest.approx(stage["speed_range_mm_s"][1] / 23.75, rel=1e-9)


def test_the_peak_intensity_helper_peaks_at_best_compression():
    device = SimDScanDevice()
    best = device.best_insertion_mm()
    assert 1.5 < best < 2.5
    device._insertion = best
    assert device.peak_intensity() == pytest.approx(1.0, abs=0.02)
    device._insertion = 0.0
    assert device.peak_intensity() < 0.8


class NoShutterCompressor:
    has_shutter = False
    shutter_is_closed = False
    full_position_range_mm = (0.0, 1.0)
    speed_range_mm_s = (0.1, 1.0)
    speed_mm_s = 0.5
    scan_position_range = ((0.0, 1.0), 10)
    position_mm = 0.25

    def move_to(self, mm):
        self.position_mm = mm


def test_a_device_without_a_shutter():
    device = SimDScanDevice()
    device.compressor = NoShutterCompressor()
    d = DScan("dscan", device=device)
    try:
        assert d.state()["shutter"] is None
        with pytest.raises(RuntimeError, match="no shutter"):
            d.close_shutter()
        d.make_safe()  # nothing to close, no error
    finally:
        d.close()


def test_without_dscanpy_the_error_says_what_to_install(monkeypatch):
    monkeypatch.setitem(sys.modules, "dscanpy", None)
    with pytest.raises(ImportError, match="Sphere's dscanpy package"):
        DScan("dscan")


def test_through_a_station():
    from flex.client import connect

    station = Station.load(FlexConfig.model_validate(
        {"instruments": {"dscan": {"driver": "sphere.dscan", "simulate": True, "time_scale": 0.01}}}))
    server = StationServer(station)
    server.start()
    try:
        assert station.failed == {}
        with connect(f"tcp://127.0.0.1:{server.port}", timeout=10.0) as remote:
            remote.dscan.move_to(2.0)
            remote.dscan.set_scan(1.0, 3.0, 64)
            assert remote.dscan.start_scan()["kind"] == "scan"
            deadline = time.monotonic() + 20
            while remote.dscan.task()["status"] == "running" and time.monotonic() < deadline:
                time.sleep(0.05)  # the station answers while the scan runs
            assert remote.dscan.task()["status"] == "done"
            assert len(remote.dscan.scan_result()["positions_mm"]) == 64
            remote.dscan.start_retrieval(100)
            while remote.dscan.task()["status"] == "running" and time.monotonic() < deadline:
                time.sleep(0.05)
            assert remote.dscan.retrieval_result()["metadata"]["pulse_width_fs"] > 10
    finally:
        server.stop()
        station.close()
