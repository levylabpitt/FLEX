"""The one FLEX process per PC: station, runner and dashboard started and stopped together."""

import socket

import pytest

from flex.client import connect
from flex.host import Host
from flex.runner import RunClient


def _free_port() -> int:
    """A station port whose events port (+1), runner port (+10) and its events port (+11)
    are all free: the four a host binds."""
    while True:
        held = []
        try:
            first = socket.socket()
            first.bind(("127.0.0.1", 0))
            held.append(first)
            port = first.getsockname()[1]
            for offset in (1, 10, 11):
                s = socket.socket()
                held.append(s)
                s.bind(("127.0.0.1", port + offset))
            return port
        except OSError:
            continue
        finally:
            for s in held:
                s.close()


@pytest.fixture
def config(tmp_path):
    server = _free_port()
    runner = server + 10
    path = tmp_path / "flex.toml"
    path.write_text(
        f'[data]\nroot = "{(tmp_path / "data").as_posix()}"\n'
        f"[server]\nport = {server}\n[runner]\nport = {runner}\n"
        "[instruments.bench]\nsimulate = true\n",
        encoding="utf-8",
    )
    return path, server, runner


def test_start_status_stop(config, tmp_path):
    path, server, runner = config
    host = Host(path)
    assert host.status() == {"station": False, "runner": False, "runner_enabled": True,
                             "instruments": [], "failed": {}, "run": None, "pending": 0,
                             "error": None}
    assert host.start() and host.start()  # a second start is a no-op
    try:
        status = host.status()
        assert status["station"] and status["runner"] and status["instruments"] == ["bench"]
        with connect(f"tcp://127.0.0.1:{server}", timeout=3.0) as station:
            assert list(station.instruments) == ["bench"]
        with RunClient(f"tcp://127.0.0.1:{runner}", timeout=3.0) as runs:
            assert runs.runs() == []
    finally:
        host.stop()
    assert host.status()["station"] is False
    assert "Instrument added: bench" in (tmp_path / "data" / "serve.log").read_text(encoding="utf-8")


def test_restart_applies_an_edited_configuration(config):
    path, server, _ = config
    host = Host(path)
    host.start()
    try:
        path.write_text(path.read_text(encoding="utf-8") + "[instruments.second]\nsimulate = true\n",
                        encoding="utf-8")
        assert host.restart()
        assert host.status()["instruments"] == ["bench", "second"]
        with connect(f"tcp://127.0.0.1:{server}", timeout=3.0) as station:  # same port, new station
            assert set(station.instruments) == {"bench", "second"}
    finally:
        host.stop()


def test_a_station_that_cannot_start_is_reported_not_raised(tmp_path):
    path = tmp_path / "flex.toml"
    path.write_text(f'[data]\nroot = "{tmp_path.as_posix()}"\n', encoding="utf-8")  # no instruments
    host = Host(path)
    assert host.start() is False
    status = host.status()
    assert status["station"] is False and "No [instruments.*]" in status["error"]
    path.write_text(path.read_text(encoding="utf-8")
                    + f"[server]\nport = {_free_port()}\n[runner]\nenabled = false\n"
                      "[instruments.bench]\nsimulate = true\n", encoding="utf-8")
    try:
        assert host.start()  # fixed, and started without leaving the process
        status = host.status()
        assert status["station"] and status["error"] is None
        assert status["runner"] is False and status["runner_enabled"] is False
    finally:
        host.stop()


def test_the_running_script_shows_in_the_status(config):
    path, _, runner = config
    host = Host(path)
    host.start()
    try:
        with RunClient(f"tcp://127.0.0.1:{runner}", timeout=3.0) as runs:
            rec = runs.submit("import time\ndef run(station):\n    time.sleep(60)\n", name="long")
            assert host.status()["run"] == {"id": rec["id"], "name": "long"}
    finally:
        host.stop()  # aborts the run
    assert host.status()["run"] is None
