"""ELVIS opens the lock-in's live viewer: found through the station, no run needed, and
a real window process that starts, stays up and is detached from the MCP connection."""

import asyncio
import json

import pytest

from flex.instrument import SimulatedInstrument
from flex.protocols.testing import FakeIFServer
from flex.server import StationServer
from flex.station import Station
from flex_drivers.levylab.lockin import Lockin
from flex_mcp import bench as bench_module
from flex_mcp.bench import Bench
from flex_mcp.server import build


@pytest.fixture
def station_with(tmp_path):
    """A station on a fake lock-in (and whatever else is given), and a Bench on it."""
    made = []

    def make(**instruments):
        station = Station(instruments, name="teststation")
        server = StationServer(station)
        server.start()
        config = tmp_path / "flex.toml"
        config.write_text(f'[data]\nroot = "{tmp_path.as_posix()}"\n[server]\nport = {server.port}\n',
                          encoding="utf-8")
        made.append((server, station))
        return Bench(config)

    yield make
    for server, station in made:
        server.stop()
        station.close()


@pytest.fixture
def lockin():
    with FakeIFServer({"IDN": {"firmware": "3.11.0.108"}}) as fake:
        li = Lockin("lockin", fake.address)
        yield li
        li.close()


@pytest.fixture
def launched(monkeypatch):
    calls = []
    monkeypatch.setattr(bench_module, "_launch_viewer", lambda args: calls.append(args) or FakeProcess())
    return calls


class FakeProcess:
    def poll(self):
        return None


def test_the_viewer_opens_on_the_stations_lockin(station_with, lockin, launched):
    bench = station_with(lockin=lockin, other=SimulatedInstrument("other"))
    opened = bench.open_live_view(iv=(2, 1), points=25)
    assert opened["instrument"] == "lockin" and opened["stream"] == "tcp://127.0.0.1:29169"
    assert launched == [["--host", "127.0.0.1", "--port", "29169", "--iv", "2", "1", "--points", "25"]]
    bench.open_live_view()
    assert launched[-1] == ["--host", "127.0.0.1", "--port", "29169"]


def test_a_station_without_a_lockin_says_so(station_with, launched):
    bench = station_with(other=SimulatedInstrument("other"))
    with pytest.raises(LookupError, match="no lock-in with a live stream"):
        bench.open_live_view()
    assert launched == []


def test_several_lockins_need_a_name(station_with, launched):
    with FakeIFServer({"IDN": {}}) as a, FakeIFServer({"IDN": {}}) as b:
        one, two = Lockin("one", a.address), Lockin("two", b.address)
        try:
            bench = station_with(one=one, two=two)
            with pytest.raises(LookupError, match="several lock-ins"):
                bench.open_live_view()
            assert bench.open_live_view("two")["instrument"] == "two"
        finally:
            one.close()
            two.close()


def test_the_number_of_open_windows_is_bounded(station_with, lockin, launched):
    bench = station_with(lockin=lockin)
    for _ in range(bench_module.MAX_VIEWERS):
        bench.open_live_view()
    with pytest.raises(RuntimeError, match="already open"):
        bench.open_live_view()


def test_elvis_has_the_tool(station_with, lockin, launched):
    server = build(station_with(lockin=lockin))

    async def go():
        from mcp import Client

        async with Client(server) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            ok = await client.call_tool("open_live_view", {"iv_ai": 1, "iv_ao": 1})
            half = await client.call_tool("open_live_view", {"iv_ai": 1})
            return tools, ok, half

    tools, ok, half = asyncio.run(go())
    assert "open_live_view" in tools
    assert json.loads(ok.content[0].text)["showing"] == "AI1 against AO1 (I-V)"
    assert half.is_error and "both iv_ai and iv_ao" in half.content[0].text


def test_a_real_viewer_process_starts_and_stays_up(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")  # no window on the test machine
    viewer = bench_module._launch_viewer(["--host", "127.0.0.1", "--port", "1"])
    try:
        assert viewer.poll() is None and viewer.stdout is None  # running, not on our stdio
    finally:
        viewer.kill()
        viewer.wait(5)


def test_a_viewer_that_fails_at_once_says_why(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with pytest.raises(RuntimeError, match="closed at once: .*invalid int value"):
        bench_module._launch_viewer(["--iv", "one", "1"])
