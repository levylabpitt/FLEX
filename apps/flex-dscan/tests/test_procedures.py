"""Procedures on the simulated d-scan, locally and through a FLEX station."""

import time

import numpy as np
import pytest

from flex.config import FlexConfig
from flex.server import StationServer
from flex.station import Station
from flex_drivers.sphere.dscan import DScan
from flex_dscan import procedures
from flex_dscan.procedures import compress, measure_pulse, optimize_insertion, scan_insertion, sweep


@pytest.fixture
def dscan():
    d = DScan.simulated("dscan", unit="insertion", time_scale=0.01)
    yield d
    d.close()


def test_a_signal_against_insertion(dscan):
    signal = dscan._device.peak_intensity  # stands in for a lock-in reading
    scan = scan_insertion(dscan, np.linspace(0, 4, 21), signal, settle_s=0)
    assert len(scan["values"]) == 21
    assert abs(scan["max_mm"] - dscan._device.best_insertion_mm()) <= 0.2 + 1e-9


def test_scan_rows_go_to_the_measurement(dscan):
    rows = []

    class Measurement:
        def add_row(self, **row):
            rows.append(row)

    scan_insertion(dscan, [0.5, 1.0, 1.5], dscan._device.peak_intensity, settle_s=0, measurement=Measurement())
    assert [r["insertion_mm"] for r in rows] == [0.5, 1.0, 1.5]
    assert set(rows[0]) == {"insertion_mm", "signal", "signal_error"}


def test_optimize_moves_to_the_peak_between_points(dscan):
    best = dscan._device.best_insertion_mm()
    result = optimize_insertion(dscan, dscan._device.peak_intensity, points=11, refine_points=9, settle_s=0)
    assert abs(result["best_mm"] - best) < 0.05
    assert dscan.state()["position_mm"] == pytest.approx(result["best_mm"], abs=1e-3)
    assert result["value_at_best"] >= max(result["coarse"]["values"]) - 1e-6


def test_optimize_can_minimize(dscan):
    result = optimize_insertion(dscan, lambda: -dscan._device.peak_intensity(), points=11, settle_s=0,
                                minimize=True)
    assert abs(result["best_mm"] - dscan._device.best_insertion_mm()) < 0.05


def test_optimize_refuses_an_empty_range(dscan):
    with pytest.raises(ValueError, match="empty"):
        optimize_insertion(dscan, dscan._device.peak_intensity, start_mm=3, stop_mm=2, settle_s=0)


def test_measure_and_compress(dscan, monkeypatch):
    monkeypatch.setattr(procedures, "POLL_S", 0.02)
    result = measure_pulse(dscan, iterations=200)
    assert result["pulse_width_fs"] > result["tl_pulse_width_fs"] > 0
    assert result["ratio_to_tl"] >= 1
    assert "GDD (fs^2)" in result["phase_fit"]["terms"]
    out = compress(dscan, iterations=200)
    assert dscan.state()["position_mm"] == pytest.approx(out["moved_to_mm"], abs=1e-3)


def test_cancelling_stops_the_procedure(dscan, monkeypatch):
    monkeypatch.setattr(procedures, "POLL_S", 0.02)
    with pytest.raises(procedures.ProcedureError, match="cancelled"):
        measure_pulse(dscan, cancelled=lambda: True)


def test_a_sweep_reads_the_signal_on_the_way(dscan):
    sim = dscan._device
    sim.time_scale = 0.2  # 3 mm of glass at 0.15 mm/s: 20 s, here 4 s
    before = dscan.state()["speed_mm_s"]
    result = sweep(dscan, 0.0, 3.0, 0.15, read=sim.peak_intensity, interval_s=0.02)
    assert dscan.state()["position_mm"] == pytest.approx(3.0, abs=1e-3)
    assert dscan.state()["speed_mm_s"] == pytest.approx(before)  # put back
    assert len(result["values"]) > 20
    assert result["positions_mm"][0] == pytest.approx(0.0, abs=0.05)
    assert result["expected_s"] == pytest.approx(20.0)
    # the signal peaks where the pulse is shortest (positions are worked out from the
    # nominal speed, so in this fast simulation they run ahead of the stage)
    assert int(np.argmax(result["values"])) not in (0, len(result["values"]) - 1)


def test_a_sweep_without_a_signal_just_moves(dscan):
    result = sweep(dscan, 1.0, 0.5, 0.1)
    assert result["values"] == [] and dscan.state()["position_mm"] == pytest.approx(0.5, abs=1e-3)
    assert abs(result["started_at"] - time.time()) < 60


def test_a_sweep_refuses_a_speed_out_of_range(dscan):
    with pytest.raises(ValueError, match="speed"):
        sweep(dscan, 0.0, 1.0, 100.0)


def test_a_closed_shutter_stops_a_procedure_with_a_clear_error(dscan):
    dscan.close_shutter()
    with pytest.raises(RuntimeError, match="shutter is closed"):
        scan_insertion(dscan, [0.5, 1.0], dscan._device.peak_intensity, settle_s=0)


def test_through_a_station():
    st = Station.load(FlexConfig.model_validate({"instruments": {"dscan": {"driver": "sphere.dscan", "simulate": True,
                                                                           "unit": "insertion", "time_scale": 0.01}}}))
    server = StationServer(st)
    server.start()
    try:
        from flex.client import RemoteStation

        remote = RemoteStation(f"tcp://127.0.0.1:{server.port}", client="test")
        try:
            dscan = remote.instruments["dscan"]
            assert dscan.state()["sim"] is True
            scan = scan_insertion(dscan, [1.0, 2.0, 3.0], st.dscan._device.peak_intensity, settle_s=0)
            assert scan["max_mm"] == 2.0
            assert st.dscan.state()["position_mm"] == pytest.approx(3.0, abs=1e-3)
        finally:
            remote.close()
    finally:
        server.stop()
        st.close()
