import pytest
from fastapi.testclient import TestClient
from ports import free_block

from flex.dashboard.app import create_app
from flex.instrument import SimulatedInstrument
from flex.server import StationServer
from flex.station import Station


def _free_ports(n):
    """Ports nothing listens on, so a station running on this PC is never touched."""
    import socket

    ports = []
    for _ in range(n):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            ports.append(s.getsockname()[1])
    return ports


@pytest.fixture
def client(tmp_path, monkeypatch):
    """A dashboard over an isolated config + fresh SQLite in tmp_path."""
    server, runner = _free_ports(2)
    config = tmp_path / "flex.toml"
    config.write_text(
        f'[data]\nroot = "{tmp_path.as_posix()}"\n'
        f'[server]\nport = {server}\n[runner]\nport = {runner}\n'
        '[instruments.sim]\ndriver = "test.sim"\naddress = ""\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("FLEX_CONFIG", str(config))
    return TestClient(create_app(), base_url="http://127.0.0.1")


@pytest.fixture
def served_station(tmp_path, monkeypatch):
    """A real StationServer plus a dashboard configured to talk to it."""
    sim = SimulatedInstrument("bench")
    sim.add_sim_parameter("gate", unit="V")
    station = Station({"bench": sim}, name="uistation")
    server = StationServer(station)
    server.start()
    config = tmp_path / "flex.toml"
    config.write_text(
        f'[data]\nroot = "{tmp_path.as_posix()}"\n'
        f'[server]\nport = {server.port}\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("FLEX_CONFIG", str(config))
    yield server, sim
    server.stop()
    station.close()


def test_station_tab_end_to_end(served_station):
    server, sim = served_station
    with TestClient(create_app(), base_url="http://127.0.0.1") as client:
        info = client.get("/api/stations").json()  # this PC's own server by default
        assert info["ok"] and info["station"] == "uistation" and info["local"]
        address = info["address"]
        assert info["instruments"]["bench"]["parameters"]["gate"]["settable"]

        with client.websocket_connect("/ws/events") as ws:
            r = client.post("/api/stations/set", json={
                "address": address, "instrument": "bench", "parameter": "gate", "value": 0.7})
            assert r.status_code == 200
            assert sim.values["gate"] == 0.7
            for _ in range(10):  # the set's event reaches the browser socket
                event = ws.receive_json()
                if event.get("parameter") == "bench.gate":
                    assert event["value"] == 0.7
                    assert event["address"] == address
                    break
            else:
                raise AssertionError("no bench.gate event on the websocket")

        r = client.post("/api/stations/get", json={
            "address": address, "instrument": "bench", "parameter": "gate"})
        assert r.json()["value"] == 0.7

        r = client.post("/api/stations/get", json={
            "address": address, "instrument": "bench", "parameter": "nope"})
        assert r.status_code == 404


def test_station_tab_connects_to_any_address(served_station):
    server, _ = served_station
    with TestClient(create_app(), base_url="http://127.0.0.1") as client:
        info = client.get(f"/api/stations?host=127.0.0.1&port={server.port}").json()
        assert info["ok"] and info["station"] == "uistation" and info["local"]
        assert info["address"] == f"tcp://127.0.0.1:{server.port}"


def test_station_tab_reports_unreachable_server(client):
    info = client.get("/api/stations?host=127.0.0.1&port=1").json()
    assert not info["ok"] and not info["local"]
    assert info["error"]
    assert not client.get("/api/stations?host=bad host&port=1").json()["ok"]
    assert not client.get("/api/stations?host=127.0.0.1&port=70000").json()["ok"]


def test_index_serves_frontend(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "FLEX Dashboard" in response.text


def test_foreign_host_rejected(client):
    assert client.get("/api/drivers", headers={"host": "evil.example"}).status_code == 403
    assert client.get("/api/drivers", headers={"host": "localhost:8756"}).status_code == 200


def test_drivers_listed(client):
    drivers = client.get("/api/drivers").json()
    assert any(d["name"] == "levylab.lockin" for d in drivers)


def test_apps_are_checked_together(client, monkeypatch):
    import threading

    from flex import components

    info = {"title": "", "description": "", "module": "m", "guide": "", "icon": ""}
    monkeypatch.setattr(components, "apps", lambda: {
        "a": {**info, "port": 1}, "b": {**info, "port": 2}, "c": {**info, "port": None}})
    both = threading.Barrier(2, timeout=5)  # passes only if two checks wait at the same time
    asked = []

    def listening(port):
        asked.append(port)
        both.wait()
        return port == 2

    monkeypatch.setattr("flex.station.listening", listening)
    listed = client.get("/api/apps?check=false").json()
    assert [a["running"] for a in listed] == [None, None, None] and not asked
    assert {a["name"]: a["running"] for a in client.get("/api/apps").json()} == {"a": False, "b": True, "c": False}


def test_config_roundtrip(client, tmp_path):
    raw = client.get("/api/config/raw").json()
    assert raw["path"].endswith("flex.toml")
    assert "[instruments.sim" in raw["text"]

    text = raw["text"] + '\n[lab]\nstation = "x"\n'
    response = client.put("/api/config/raw", json={"text": text})
    assert response.status_code == 200 and not response.json()["restarted"]  # no station running
    assert client.get("/api/config/raw").json()["text"] == text


def test_invalid_config_rejected(client):
    response = client.put("/api/config/raw", json={"text": "[db]\nbackend = 3"})
    assert response.status_code == 422
    response = client.put("/api/config/raw", json={"text": "not toml ["})
    assert response.status_code == 422


def test_probe_driver(client, monkeypatch):
    from flex.instrument import SimulatedInstrument

    monkeypatch.setattr("flex.components.resolve_driver", lambda name: SimulatedInstrument)
    result = client.post("/api/drivers/levylab.lockin/probe", json={}).json()
    assert result["ok"] and result["idn"]["model"] == "SimulatedInstrument"


def test_probe_unresolvable_driver_reports_error(client):
    result = client.post("/api/drivers/acme.widget/probe", json={}).json()
    assert not result["ok"]
    assert "acme.widget" in result["error"]


def test_experiments_endpoints(client, tmp_path):
    from flex.config import FlexConfig
    from flex_exp import Experiment

    cfg = FlexConfig.model_validate({"data": {"root": str(tmp_path)}})
    with Experiment("dash", name="demo", config=cfg, cell_log=False) as exp:
        with exp.measurement("IV") as m:
            m.add_row(x=1.0)
        exp.note("hello dashboard")

    experiments = client.get("/api/experiments").json()
    assert experiments[0]["user"] == "dash"

    detail = client.get(f"/api/experiments/{exp.id}").json()
    assert detail["measurements"][0]["id"] == m.id
    assert detail["measurements"][0]["file"]["uri"].endswith(".h5")
    assert any(n["text"] == "hello dashboard" for n in detail["notes"])

    assert client.get("/api/experiments/nope").status_code == 404


def test_writes_need_a_json_content_type(client):
    # another site's form post cannot send one without a CORS preflight
    assert client.post("/api/app/stop", content=b"", headers={"content-type": "text/plain"}).status_code == 403


def test_app_status_when_the_station_is_down(client):
    status = client.get("/api/app").json()
    assert status["station"] is False and status["runner"] is False
    assert client.post("/api/app/explode", json={}).status_code == 404


def test_runs_endpoints(tmp_path, monkeypatch):
    import time

    from flex.instrument import SimulatedInstrument
    from flex.runner import RunClient, RunServer
    from flex.server import StationServer
    from flex.station import Station

    station = Station({"bench": SimulatedInstrument("bench")}, name="teststation")
    stations = StationServer(station)
    stations.start()
    runner = RunServer(f"tcp://127.0.0.1:{stations.port}", root=tmp_path / "runs")
    runner.start()
    config = tmp_path / "flex.toml"
    config.write_text(f'[data]\nroot = "{tmp_path.as_posix()}"\n[runner]\nport = {runner.port}\n', encoding="utf-8")
    monkeypatch.setenv("FLEX_CONFIG", str(config))
    client = TestClient(create_app(), base_url="http://127.0.0.1")
    try:
        assert client.get("/api/runs").json() == []
        assert client.post("/api/runs/abort", json={}).status_code == 409  # nothing is running

        with RunClient(f"tcp://127.0.0.1:{runner.port}", timeout=3.0) as submitter:
            run_id = submitter.submit("def run(station):\n    print('hi')\n    return {'v': [1, 2, 3]}\n")["id"]
            submitter.wait(run_id)
        listed = client.get("/api/runs").json()
        assert [r["id"] for r in listed] == [run_id] and listed[0]["status"] == "done"
        detail = client.get(f"/api/runs/{run_id}").json()
        assert detail["log"] == ["hi"] and detail["result"] == {"v": [1, 2, 3]}
        assert client.get(f"/api/runs/{run_id}?since=1").json()["log"] == []  # only lines after `since`
    finally:
        runner.stop()
        stations.stop()
        station.close()
    time.sleep(0.2)
    assert client.get("/api/runs").status_code == 503


def test_station_tab_shows_failed_instruments_and_the_lease(served_station):
    from flex.protocols.zmq import ZMQInstrument

    server, _ = served_station
    server.station.failed["lockin"] = "no device"
    with ZMQInstrument("holder", f"tcp://127.0.0.1:{server.port}", timeout=3.0) as link:
        link.call("leaseAcquire", {"holder": "run-7", "token": "t", "ttl": 30})
        with TestClient(create_app(), base_url="http://127.0.0.1") as client:
            info = client.get("/api/stations").json()
    assert info["failed"] == {"lockin": "no device"} and info["lease"] == "run-7"


@pytest.mark.parametrize("run", [None, {"id": "r1", "name": "sweep"}])
def test_saving_the_config_restarts_an_idle_station(client, monkeypatch, tmp_path, run):
    path = tmp_path / "flex.toml"
    old = path.read_text(encoding="utf-8")
    seen = []

    class FakeHost:
        config_path = None

        def read_config(self):
            from flex.config import load_config

            return load_config()

        def status(self):
            return {"station": True, "run": run}

        def stop(self):
            seen.append(("stop", path.read_text(encoding="utf-8")))

        def start(self):
            seen.append(("start", path.read_text(encoding="utf-8")))

    app = TestClient(create_app(FakeHost()), base_url="http://127.0.0.1")

    new = old + '\n[lab]\nname = "x"\n'
    r = app.put("/api/config/raw", json={"text": new}).json()
    if run:  # never abort a run to apply a config edit
        assert not r["restarted"] and r["run"] == run and seen == []
    else:  # stopped under the old file, started under the new one
        assert r["restarted"] and seen == [("stop", old), ("start", new)]


def test_make_safe_reaches_the_station(served_station):
    import time

    server, sim = served_station
    sim.apply_safe({"gate": 0})
    sim.parameters["gate"].set(2.0)
    with TestClient(create_app(), base_url="http://127.0.0.1") as client:
        address = client.get("/api/stations").json()["address"]
        r = client.post("/api/stations/safe", json={"address": address})
        assert r.status_code == 200 and r.json()["instruments"] == ["bench"]
        deadline = time.monotonic() + 5
        while sim.values["gate"] != 0 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert sim.values["gate"] == 0
        assert client.post("/api/stations/safe", json={"address": "tcp://127.0.0.1:1"}).status_code == 502


def test_start_and_stop_act_on_the_host_the_dashboard_lives_in(tmp_path, monkeypatch):
    from flex.host import Host

    server = free_block()
    runner = server + 10
    config = tmp_path / "flex.toml"
    config.write_text(
        f'[data]\nroot = "{tmp_path.as_posix()}"\n[server]\nport = {server}\n'
        f'[runner]\nport = {runner}\n[instruments.bench]\nsimulate = true\n', encoding="utf-8")
    monkeypatch.setenv("FLEX_CONFIG", str(config))
    host = Host()
    client = TestClient(create_app(host), base_url="http://127.0.0.1")
    try:
        assert client.get("/api/app").json()["station"] is False
        assert client.post("/api/app/start", json={}).status_code == 200
        status = client.get("/api/app").json()
        assert status["station"] and status["instruments"] == ["bench"]
        assert client.post("/api/app/stop", json={}).status_code == 200
        assert client.get("/api/app").json()["station"] is False
    finally:
        host.stop()


def test_the_dashboard_follows_the_hosts_configuration_file(tmp_path, monkeypatch):
    """`flex serve --config x.toml`: the dashboard shows and edits x.toml, not the default file."""
    from flex.host import Host

    server = _free_ports(1)[0]
    other = tmp_path / "other.toml"
    other.write_text(
        "[data]\n" + f'root = "{tmp_path.as_posix()}"\n' + f"[server]\nport = {server}\n"
        "[runner]\nenabled = false\n[instruments.bench]\nsimulate = true\n", encoding="utf-8")
    monkeypatch.delenv("FLEX_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    host = Host(other)
    host.start()
    try:
        with TestClient(create_app(host), base_url="http://127.0.0.1") as client:
            info = client.get("/api/stations").json()
            assert info["ok"] and info["port"] == server and list(info["instruments"]) == ["bench"]
            assert client.get("/api/config/raw").json()["path"] == str(other)
    finally:
        host.stop()


def test_a_second_start_can_ask_the_running_app_for_its_window(client):
    from flex.host import Host

    assert client.post("/api/app/show", json={}).json() == {"shown": False}  # `flex serve`: no window
    host, shown = Host(), []
    host.show_window = lambda: shown.append(True)
    with_window = TestClient(create_app(host), base_url="http://127.0.0.1")
    assert with_window.post("/api/app/show", json={}).json() == {"shown": True} and shown == [True]


def test_the_icon_is_served(client):
    response = client.get("/icon.png")
    assert response.status_code == 200 and response.headers["content-type"] == "image/png"


def test_the_logo_is_served(client):
    for name in ("logo.svg", "logo-dark.svg"):
        response = client.get("/" + name)
        assert response.status_code == 200 and response.headers["content-type"] == "image/svg+xml"
        assert response.text.startswith("<svg")
    assert client.get("/other.svg").status_code == 404


def test_the_page_loads_its_scripts_and_styles(client):
    page = client.get("/").text
    assert "__VERSION__" not in page  # every load asks for this version's files
    for name in ("plot.js", "app.js", "bench.js", "runs.js", "setup.js", "flex.css"):
        assert f"/static/{name}?v=" in page
        response = client.get(f"/static/{name}")
        assert response.status_code == 200 and response.headers["cache-control"] == "no-cache"
    assert client.get("/static/app.js").headers["content-type"].startswith("text/javascript")
    assert client.get("/static/flex.css").headers["content-type"].startswith("text/css")
    # only the page's own scripts and styles, nothing else from the package
    for path in ("/static/nope.js", "/static/app.py", "/static/..%2Fapp.py", "/static/..%5Capp.js"):
        assert client.get(path).status_code == 404


def test_the_opening_animation_plays_only_on_request(client):
    page = client.get("/").text
    assert 'has("splash")' in page  # only when the app asks, with /?splash=1
    assert page.count('id=\\"splash\\"') == 1 and "<video" not in page  # drawn by the page, no media file
    assert client.get("/splash.mp4").status_code == 404


def test_a_waiting_run_is_approved_or_rejected_from_the_dashboard(tmp_path, monkeypatch):
    import time

    from flex.host import Host
    from flex.runner import RunClient

    server = free_block()
    config = tmp_path / "flex.toml"
    config.write_text(
        "[data]\n" + f'root = "{tmp_path.as_posix()}"\n' + f"[server]\nport = {server}\n"
        f"[runner]\nport = {server + 10}\n" + "[instruments.bench]\nsimulate = true\n", encoding="utf-8")
    host = Host(config)
    host.start()
    client = TestClient(create_app(host), base_url="http://127.0.0.1")
    try:
        with RunClient(f"tcp://127.0.0.1:{server + 10}", timeout=3.0) as agent:
            first = agent.submit("def run(station):\n    return {'ok': True}\n", origin="mcp")["id"]
            second = agent.submit("def run(station):\n    return 1\n", origin="mcp")["id"]
        assert client.get("/api/app").json()["pending"] == 2
        shown = client.get(f"/api/runs/{first}").json()
        assert shown["status"] == "pending" and "def run(station)" in shown["script"]

        assert client.post(f"/api/runs/{second}/reject", json={"reason": "no"}).json()["status"] == "rejected"
        assert client.post(f"/api/runs/{first}/approve", json={}).json()["status"] == "running"
        deadline = time.monotonic() + 15
        while client.get(f"/api/runs/{first}").json()["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.2)
        assert client.get(f"/api/runs/{first}").json()["result"] == {"ok": True}
        assert client.get("/api/app").json()["pending"] == 0
        assert client.post(f"/api/runs/{first}/approve", json={}).status_code == 409  # decided once
    finally:
        host.stop()
