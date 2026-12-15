"""The live plot's data path: a measurement in a run -> data.jsonl -> the runner -> the dashboard."""

import json

import pytest

from flex import livefeed
from flex.livefeed import MeasurementFeed, RunData


@pytest.fixture
def run_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEX_RUN_DIR", str(tmp_path))
    monkeypatch.setattr(livefeed, "_writer", None)
    return tmp_path


def test_a_feed_outside_a_run_does_nothing(monkeypatch, tmp_path):
    monkeypatch.delenv("FLEX_RUN_DIR", raising=False)
    monkeypatch.setattr(livefeed, "_writer", None)
    feed = MeasurementFeed("m1")
    assert not feed.active
    feed.start([{"name": "x", "unit": "", "role": "column"}])
    feed.row({"x": 1})
    feed.end()
    assert not list(tmp_path.iterdir())


def test_rows_reach_the_runners_copy_in_order(run_dir):
    feed = MeasurementFeed("m1", "iv")
    feed.start([{"name": "gate", "unit": "V", "role": "axis", "values": [0, 1]},
                {"name": "i", "unit": "A", "role": "measured"}])
    feed.row({"gate": 0, "i": 1e-6})
    feed.row({"gate": 1, "i": float("nan"), "extra": 5})  # not a number: null; unknown keys ignored
    data = RunData(run_dir / livefeed.FILE)
    livefeed._writer.flush()
    data.update()
    view = data.view()
    assert view["id"] == "m1" and view["rows"] == [[0.0, 1e-6], [1.0, None]]
    (m,) = view["measurements"]
    assert m["name"] == "iv" and m["count"] == 2 and m["ended"] is None
    assert m["columns"][0] == {"name": "gate", "unit": "V", "role": "axis", "values": [0.0, 1.0], "count": 2}

    feed.row({"gate": 0, "i": 2e-6})
    feed.end(aborted=True)
    data.update()
    view = data.view(since=2)
    assert view["start"] == 2 and view["rows"] == [[0.0, 2e-6]]
    assert view["measurements"][0]["aborted"] and view["measurements"][0]["ended"]


def test_a_half_written_line_waits_for_the_next_read(tmp_path):
    path = tmp_path / livefeed.FILE
    start = json.dumps({"t": "start", "id": "m", "columns": [{"name": "x", "role": "column"}]})
    path.write_text(start + "\n" + '{"t": "rows", "id": "m", "ro', encoding="utf-8")
    data = RunData(path)
    data.update()
    assert data.view()["rows"] == []
    with open(path, "a", encoding="utf-8") as f:
        f.write('ws": [[1], [2]]}\n')
    data.update()
    assert data.view()["rows"] == [[1], [2]]


def test_the_runner_keeps_only_the_newest_rows_past_its_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(RunData, "MAX_ROWS", 3)
    path = tmp_path / livefeed.FILE
    lines = [{"t": "start", "id": "m", "columns": [{"name": "x", "role": "column"}]},
             {"t": "rows", "id": "m", "rows": [[i] for i in range(5)]}]
    path.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    data = RunData(path)
    data.update()
    view = data.view()
    assert view["measurements"][0]["count"] == 5
    assert view["start"] == 2 and view["rows"] == [[2], [3], [4]]


def test_a_scan_in_a_run_is_served_live(tmp_path, monkeypatch):
    """End to end: a Scan inside a real run, read back through the runner and the dashboard."""
    from fastapi.testclient import TestClient

    from flex.dashboard.app import create_app
    from flex.instrument import SimulatedInstrument
    from flex.runner import RunClient, RunServer
    from flex.server import StationServer
    from flex.station import Station

    config = tmp_path / "flex.toml"
    config.write_text(f'[data]\nroot = "{tmp_path.as_posix()}"\n', encoding="utf-8")
    station = Station({"bench": SimulatedInstrument("bench")}, name="teststation")
    stations = StationServer(station)
    stations.start()
    runner = RunServer(f"tcp://127.0.0.1:{stations.port}", root=tmp_path / "runs", config=config)
    runner.start()
    script = (
        "from flex_exp import Experiment, Scan, sweep\n"
        "def run(station):\n"
        "    with Experiment('t', name='live', cell_log=False, notify=False) as exp:\n"
        "        Scan(sweep(lambda v: None, [0, 1, 2], name='gate', unit='V'),\n"
        "             sweep(lambda v: None, [10, 20], name='bias', unit='mV'))\\\n"
        "            .measure(i=lambda: 1.5).run(exp, name='grid', progress=False)\n"
    )
    try:
        with RunClient(f"tcp://127.0.0.1:{runner.port}", timeout=5.0) as client:
            run_id = client.submit(script)["id"]
            assert client.wait(run_id)["status"] == "done", client.run(run_id)["log"]
            data = client.data(run_id)
        (m,) = data["measurements"]
        assert m["name"] == "grid" and m["count"] == 6 and m["ended"] and not m["aborted"]
        assert [(c["name"], c["role"], c.get("count")) for c in m["columns"]] == [
            ("gate", "axis", 3), ("bias", "axis", 2), ("i", "measured", None)]
        assert data["rows"] == [[g, b, 1.5] for g in (0, 1, 2) for b in (10, 20)]

        config.write_text(config.read_text() + f"[runner]\nport = {runner.port}\n", encoding="utf-8")
        monkeypatch.setenv("FLEX_CONFIG", str(config))
        dashboard = TestClient(create_app(), base_url="http://127.0.0.1")
        served = dashboard.get(f"/api/runs/{run_id}/data?since=4").json()
        assert served["start"] == 4 and served["rows"] == [[2, 10, 1.5], [2, 20, 1.5]]
    finally:
        runner.stop()
        stations.stop()
        station.close()
