"""End-to-end station server tests over localhost ZMQ."""

import queue
import time

import pytest

from flex.client import connect
from flex.config import FlexConfig
from flex.instrument import Numbers, SimulatedInstrument, limits, read
from flex.server import StationServer
from flex.station import Station


class Bench(SimulatedInstrument):
    """A driver with operations of its own: a limited write, a marked read, a safe state."""

    @limits(volts=(-10, 10))
    def output(self, channel: int, volts: float) -> None:
        """Drive ``channel`` to ``volts``."""
        self.values[f"out{channel}"] = volts

    @read
    def measure(self) -> float:
        return 0.125

    def safe(self) -> None:
        self.values["out1"] = 0.0


@pytest.fixture
def served():
    sim = Bench("bench")
    sim.add_sim_parameter("gate", unit="V", vals=Numbers(-5, 5))
    sim.add_sim_parameter("x", initial=0.25, unit="V")
    station = Station({"bench": sim}, name="teststation")
    server = StationServer(station)  # random ports
    server.start()
    remote = connect(f"tcp://127.0.0.1:{server.port}", timeout=3.0)
    yield station, server, remote
    remote.close()
    server.stop()
    station.close()


def test_describe_and_proxies(served):
    station, server, remote = served
    assert remote.name == "teststation"
    assert list(remote.instruments) == ["bench"]
    bench = remote.bench
    assert set(bench.parameters) == {"gate", "x"}
    assert bench.parameters["gate"].unit == "V"


def test_remote_get_set(served):
    station, server, remote = served
    remote.bench.gate(1.5)
    assert remote.bench.gate() == 1.5
    assert station.bench.values["gate"] == 1.5  # actually reached the instrument


def test_remote_method_call_and_idn(served):
    station, server, remote = served
    assert remote.bench.idn()["model"] == "SimulatedInstrument"
    remote.bench.output(1, 2.5)
    assert station.bench.values["out1"] == 2.5
    assert remote.bench.measure() == 0.125


def test_remote_validation_error(served):
    station, server, remote = served
    from flex.protocols import ZMQInstrumentError

    with pytest.raises(ZMQInstrumentError, match="outside"):
        remote.bench.gate(99)


def test_unknown_instrument_and_method(served):
    station, server, remote = served
    from flex.protocols import ZMQInstrumentError

    with pytest.raises(ZMQInstrumentError, match="No instrument"):
        remote._link.call("get", {"instrument": "nope", "parameter": "x"})
    with pytest.raises(ZMQInstrumentError, match="Unknown method"):
        remote._link.call("frobnicate")


def test_snapshot_over_wire(served):
    station, server, remote = served
    snap = remote.snapshot(read=True)
    assert snap["bench"]["parameters"]["x"]["value"] == 0.25


def test_event_stream(served):
    station, server, remote = served
    received: queue.Queue = queue.Queue()
    sub = remote.subscribe(received.put)
    time.sleep(0.3)  # let SUB join
    remote.bench.gate(2.0)
    event = received.get(timeout=3)
    assert event["event"] == "parameter.update"
    assert event["parameter"] == "bench.gate"
    assert event["value"] == 2.0
    assert event["kind"] == "set"
    assert isinstance(event["seq"], int)
    sub.stop()


def test_parameter_cache_local():
    sim = SimulatedInstrument("s")
    gate = sim.add_sim_parameter("gate")
    assert gate.cache is None
    gate(1.0)
    assert gate.cache == 1.0 and gate.cache_time is not None


def test_station_load_from_config():
    cfg = FlexConfig.model_validate({"instruments": {"bench": {"simulate": True}}})
    with Station.load(cfg) as station:
        assert station.bench.idn()["model"] == "SimulatedInstrument"


def test_one_bad_instrument_does_not_take_down_the_others():
    cfg = FlexConfig.model_validate({
        "instruments": {
            "bench": {"simulate": True},
            "broken": {"driver": "flex.instrument:Instrument", "address": "nope"},  # bad args -> raises
        }
    })
    with Station.load(cfg) as station:
        assert list(station.instruments) == ["bench"]
        assert "broken" in station.failed
        assert station.bench.idn()["model"] == "SimulatedInstrument"


def test_background_logging(tmp_path):
    cfg = FlexConfig.model_validate({"data": {"root": str(tmp_path)}})
    sim = SimulatedInstrument("bench")
    sim.add_sim_parameter("x", initial=1.25, unit="V")
    station = Station({"bench": sim}, name="logstation", config=cfg)
    server = StationServer(station, monitor={"bench": (["x"], 0.1)})
    server.start()
    try:
        time.sleep(0.6)
    finally:
        server.stop()
        station.close()

    store = cfg.build_db()
    try:
        rows = store.list_monitor("bench.x")
        assert len(rows) >= 3  # several 0.1s polls landed
        assert rows[0].value == 1.25
        assert rows[0].unit == "V"
        assert rows[0].station == "logstation"
        assert store.list_monitor("bench.nope") == []
    finally:
        store.close()


def test_monitor_stores_only_its_timed_reads(tmp_path):
    cfg = FlexConfig.model_validate({"data": {"root": str(tmp_path)}})
    sim = SimulatedInstrument("bench")
    sim.add_sim_parameter("gate", unit="V")
    station = Station({"bench": sim}, name="logstation", config=cfg)
    server = StationServer(station, monitor={"bench": (["gate"], 60)})  # one timed read, at start
    server.start()
    remote = connect(f"tcp://127.0.0.1:{server.port}", timeout=3.0)
    try:
        time.sleep(0.3)
        remote.bench.gate(0.7)  # a client's set
        for _ in range(5):
            remote.bench.gate()  # and a client's reads
        time.sleep(0.5)  # let the writer thread land whatever was queued
    finally:
        remote.close()
        server.stop()
        station.close()

    store = cfg.build_db()
    try:
        assert [r.value for r in store.list_monitor("bench.gate")] == [0.0]
    finally:
        store.close()


def test_array_parameter_over_the_wire():
    import numpy as np

    sim = SimulatedInstrument("li")
    sim.add_parameter("waveform", getter=lambda: np.linspace(0, 1, 100), unit="V")
    station = Station({"li": sim}, name="t")
    server = StationServer(station)
    server.start()
    remote = connect(f"tcp://127.0.0.1:{server.port}", timeout=3.0)
    events = []
    remote.subscribe(events.append)
    try:
        wf = remote.li.waveform()
        assert wf == pytest.approx(list(np.linspace(0, 1, 100)))
        deadline = time.time() + 3
        while time.time() < deadline:
            values = [e["value"] for e in events
                      if e.get("parameter") == "li.waveform" and e.get("value") is not None]
            if values:
                break
            time.sleep(0.05)
        assert values and len(values[0]) == 100
    finally:
        remote.close()
        server.stop()
        station.close()


def test_outbox_buffers_while_db_down(tmp_path, monkeypatch):
    def always_down(self):
        raise RuntimeError("down")

    monkeypatch.setattr(FlexConfig, "build_db", always_down)
    monkeypatch.setattr("flex.server.time.sleep", lambda s: None)  # don't wait out the 5s backoff

    cfg = FlexConfig.model_validate({
        "data": {"root": str(tmp_path)},
        "db": {"backend": "postgres", "dsn": "postgresql://irrelevant/irrelevant"},
    })
    sim = SimulatedInstrument("bench")
    sim.add_sim_parameter("x", initial=5.0, unit="V")
    station = Station({"bench": sim}, name="s", config=cfg)
    server = StationServer(station, monitor={"bench": (["x"], 0.1)})
    server.start()
    try:
        from flex.db.sqlite import SQLiteStore

        deadline = time.time() + 3
        outbox_rows = []
        while time.time() < deadline and not outbox_rows:
            time.sleep(0.05)
            outbox = SQLiteStore(path=tmp_path / "monitor_outbox.db")
            outbox_rows = outbox.list_monitor("bench.x")
            outbox.close()
        assert outbox_rows  # buffered locally instead of lost
    finally:
        server.stop()
        station.close()


def test_outbox_drains_once_db_reachable(tmp_path, monkeypatch):
    from flex.db.sqlite import SQLiteStore
    from flex.metadata import MonitorRecord

    # simulate leftover data from a prior run that crashed while the DB was down
    outbox = SQLiteStore(path=tmp_path / "monitor_outbox.db")
    outbox.record_monitor(MonitorRecord(parameter="bench.x", value=1.23, station="s", unit="V"))
    outbox.close()

    primary_path = tmp_path / "primary.db"
    monkeypatch.setattr(FlexConfig, "build_db", lambda self: SQLiteStore(path=primary_path))

    cfg = FlexConfig.model_validate({
        "data": {"root": str(tmp_path)},
        "db": {"backend": "postgres", "dsn": "postgresql://irrelevant/irrelevant"},
    })
    sim = SimulatedInstrument("bench")
    station = Station({"bench": sim}, name="s", config=cfg)
    server = StationServer(station, monitor={"bench": (["idn"], 999)})
    server.start()
    try:
        deadline = time.time() + 3
        primary = None
        while time.time() < deadline:
            time.sleep(0.05)
            primary = SQLiteStore(path=primary_path)
            if primary.list_monitor("bench.x"):
                break
            primary.close()
            primary = None
    finally:
        server.stop()
        station.close()

    assert primary is not None
    try:
        assert primary.list_monitor("bench.x")[0].value == 1.23
    finally:
        primary.close()
    outbox = SQLiteStore(path=tmp_path / "monitor_outbox.db")
    try:
        assert outbox.list_monitor("bench.x") == []  # drained
    finally:
        outbox.close()


def test_serving_continues_when_db_unavailable_at_start(monkeypatch):
    cfg = FlexConfig.model_validate({"db": {"backend": "postgres", "dsn": "postgresql://nope/nope"}})
    sim = SimulatedInstrument("bench")
    sim.add_sim_parameter("x", initial=1.0, unit="V")
    station = Station({"bench": sim}, name="s", config=cfg)
    server = StationServer(station, monitor={"bench": (["x"], 60)})
    server.start()
    try:
        remote = connect(f"tcp://127.0.0.1:{server.port}", timeout=3.0)
        assert remote.bench.x() == 1.0  # control plane unaffected by a dead DB
        remote.close()
    finally:
        server.stop()
        station.close()


def test_monitor_db_reconnects_after_startup_failure(tmp_path, monkeypatch):
    calls = {"n": 0}
    real_build = FlexConfig.build_db

    def flaky_build(self):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("db not ready yet")
        return real_build(self)

    monkeypatch.setattr(FlexConfig, "build_db", flaky_build)
    monkeypatch.setattr("flex.server.time.sleep", lambda s: None)  # skip the 5s backoff

    cfg = FlexConfig.model_validate({"data": {"root": str(tmp_path)}})
    sim = SimulatedInstrument("bench")
    sim.add_sim_parameter("x", initial=2.0, unit="V")
    station = Station({"bench": sim}, name="s", config=cfg)
    server = StationServer(station, monitor={"bench": (["x"], 60)})
    server.start()
    try:
        deadline = time.time() + 3
        while calls["n"] < 2 and time.time() < deadline:
            time.sleep(0.05)
        time.sleep(0.3)  # let the now-working store write the first poll
    finally:
        server.stop()
        station.close()

    assert calls["n"] >= 2
    store = cfg.build_db()
    try:
        assert store.list_monitor("bench.x")
    finally:
        store.close()


def test_monitor_write_retries_transient_failure(tmp_path, monkeypatch):
    cfg = FlexConfig.model_validate({"data": {"root": str(tmp_path)}})
    sim = SimulatedInstrument("bench")
    sim.add_sim_parameter("x", initial=9.0, unit="V")
    station = Station({"bench": sim}, name="s", config=cfg)
    server = StationServer(station, monitor={"bench": (["x"], 60)})

    from flex.db.sqlite import SQLiteStore

    real_record = SQLiteStore.record_monitor
    calls = {"n": 0}

    def flaky(self, record, **extra):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("simulated transient lock")
        return real_record(self, record, **extra)

    monkeypatch.setattr(SQLiteStore, "record_monitor", flaky)
    server.start()
    try:
        time.sleep(1.0)  # first attempt fails, retry (0.2s backoff) succeeds
    finally:
        server.stop()
        station.close()

    assert calls["n"] >= 2
    store = cfg.build_db()
    try:
        assert store.list_monitor("bench.x")  # the record survived the retry
    finally:
        store.close()


def test_monitor_store_roundtrip_array(tmp_path):
    import numpy as np

    from flex.metadata import MonitorRecord

    cfg = FlexConfig.model_validate({"data": {"root": str(tmp_path)}})
    store = cfg.build_db()
    try:
        store.record_monitor(MonitorRecord(parameter="spec.spectrum",
                                           value=np.linspace(0, 1, 5), station="s"))
        (row,) = store.list_monitor("spec.spectrum")
        assert row.value == [0.0, 0.25, 0.5, 0.75, 1.0]
    finally:
        store.close()


def test_describe_reports_failed_instruments(served):
    station, _, remote = served
    station.failed["lockin"] = "no device"
    assert remote.describe()["failed"] == {"lockin": "no device"}


def test_a_lease_blocks_writes_but_not_reads(served):
    from flex.client import RemoteStation
    from flex.protocols.zmq import ZMQInstrumentError

    station, server, remote = served
    address = f"tcp://127.0.0.1:{server.port}"
    remote._link.call("leaseAcquire", {"holder": "run-1", "token": "t1", "ttl": 30})
    assert remote.describe()["lease"] == "run-1"

    assert remote.bench.gate() == 0.0  # reads pass
    assert remote.bench.idn()["model"] == "SimulatedInstrument"
    with pytest.raises(ZMQInstrumentError, match="bench is in use by run-1"):
        remote.bench.gate(1.0)
    with pytest.raises(ZMQInstrumentError, match="in use by run-1"):
        remote.bench.output(1, 1.0)
    assert remote.bench.measure() == 0.125  # marked @read
    with pytest.raises(ZMQInstrumentError, match="in use by run-1"):  # a second holder cannot take it
        remote._link.call("leaseAcquire", {"holder": "run-2", "token": "t2", "ttl": 30})

    with RemoteStation(address, timeout=3.0, lease="t1") as owner:  # the holder's own token passes
        owner.bench.gate(1.5)
    assert station.bench.values["gate"] == 1.5

    remote._link.call("leaseRelease", {"token": "wrong"})  # only the holder can release
    assert remote.describe()["lease"] == "run-1"
    remote._link.call("leaseRelease", {"token": "t1"})
    remote.bench.gate(0.5)
    assert remote.describe()["lease"] is None


def test_a_lease_expires_without_renewal(served):
    _, _, remote = served
    remote._link.call("leaseAcquire", {"holder": "run-1", "token": "t1", "ttl": 0.2})
    time.sleep(0.4)
    remote.bench.gate(1.0)  # the holder went quiet, so the station is free again


def test_proxy_offers_the_drivers_methods_for_completion(served):
    _, _, remote = served
    bench = remote.bench
    assert vars(remote)["bench"] is bench  # real attributes: marimo's jedi won't run __getattr__
    assert {"output", "measure"} <= set(vars(bench))
    assert {"output", "measure"} <= set(dir(bench))
    assert "output(channel" in bench.output.__doc__  # signature in the hover text
    assert "Drive ``channel``" in bench.output.__doc__
    assert "methods" not in remote.describe()["instruments"]["bench"]  # status polls stay small


# -- rules the server enforces ---------------------------------------------------


def _collect(remote, events):
    seen = []
    remote.subscribe(seen.append, events=events)
    time.sleep(0.3)  # let the SUB socket connect
    return seen


def _wait_until(condition, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def test_describe_carries_limits_and_which_operations_read(served):
    _, _, remote = served
    bench = remote.describe(methods=True)["instruments"]["bench"]
    assert bench["parameters"]["gate"]["limits"] == {"min": -5, "max": 5}
    assert bench["parameters"]["x"]["limits"] is None
    assert bench["methods"]["output"]["limits"] == {"volts": {"min": -10, "max": 10}}
    assert bench["methods"]["output"]["read"] is False
    assert bench["methods"]["measure"]["read"] is True


def test_a_method_limit_holds_for_remote_calls(served):
    from flex.protocols import ZMQInstrumentError

    station, _, remote = served
    with pytest.raises(ZMQInstrumentError, match="outside"):
        remote.bench.output(1, 11)
    assert "out1" not in station.bench.values


def test_only_the_drivers_operations_can_be_called(served):
    from flex.protocols import ZMQInstrumentError

    station, _, remote = served
    for name in ("write", "query", "close", "add_parameter", "apply_limits", "_address", "values"):
        with pytest.raises(ZMQInstrumentError, match="no operation"):
            remote.bench.call(name, "x")
    assert station.bench.sent == []  # nothing reached the transport


def test_writes_through_call_are_published(served):
    _, _, remote = served
    seen = _collect(remote, ("instrument.call",))
    remote.bench.output(2, 1.0)
    remote.bench.measure()  # a read: not recorded
    assert _wait_until(lambda: seen)
    time.sleep(0.2)
    assert [(e["instrument"], e["method"], e["args"], e["error"]) for e in seen] == [
        ("bench", "output", [2, 1.0], None)]


def test_safe_reaches_every_instrument_even_while_leased(served):
    station, _, remote = served
    remote.bench.output(1, 3.0)
    remote._link.call("leaseAcquire", {"holder": "run-1", "token": "t1", "ttl": 30})
    seen = _collect(remote, ("instrument.safe",))
    remote.safe()  # not the holder, still allowed
    assert _wait_until(lambda: station.bench.values["out1"] == 0.0)
    assert _wait_until(lambda: seen) and seen[0]["instrument"] == "bench" and seen[0]["error"] is None


def test_a_lease_that_is_not_renewed_expires_into_the_safe_state(served):
    station, _, remote = served
    remote.bench.output(1, 3.0)
    remote._link.call("leaseAcquire", {"holder": "run-1", "token": "t1", "ttl": 0.3})
    assert _wait_until(lambda: station.bench.values["out1"] == 0.0)
    assert remote.describe()["lease"] is None


def test_releasing_a_lease_makes_safe_only_when_asked(served):
    station, _, remote = served
    for safe, expected in ((False, 3.0), (True, 0.0)):
        station.bench.values["out1"] = 3.0
        remote._link.call("leaseAcquire", {"holder": "run-1", "token": "t1", "ttl": 30})
        remote._link.call("leaseRelease", {"token": "t1", "safe": safe})
        time.sleep(0.3)
        assert station.bench.values["out1"] == expected


def test_a_token_is_required_once_set():
    from flex.protocols import ZMQInstrument, ZMQInstrumentError

    sim = Bench("bench")
    station = Station({"bench": sim}, name="teststation")
    server = StationServer(station, token="s3cret")
    server.start()
    address = f"tcp://127.0.0.1:{server.port}"
    try:
        with ZMQInstrument("probe", address, timeout=3.0) as anonymous:  # ACK needs no token
            for method in ("describe", "snapshot", "safe"):
                with pytest.raises(ZMQInstrumentError, match="Unauthorized"):
                    anonymous.call(method)
            with pytest.raises(ZMQInstrumentError, match="Unauthorized"):
                anonymous.call("call", {"instrument": "bench", "method": "output", "args": [1, 1.0]})
        with pytest.raises(ZMQInstrumentError, match="Unauthorized"):
            connect(address, timeout=3.0, token="wrong")
        with connect(address, timeout=3.0, token="s3cret") as remote:
            remote.bench.output(1, 1.0)
        assert sim.values["out1"] == 1.0
    finally:
        server.stop()
        station.close()


def test_describe_lists_the_clients_it_has_heard_from(served):
    _, server, remote = served
    address = f"tcp://127.0.0.1:{server.port}"
    with connect(address, timeout=3.0, client="notebook of jane"), \
            connect(address, timeout=3.0, client="notebook of jane") as second:
        second.bench.measure()
        clients = {c["client"]: c for c in remote.describe()["clients"]}
    jane = clients["notebook of jane"]
    assert jane["address"] == "127.0.0.1" and jane["connections"] == 2  # one row per PC and label
    assert jane["requests"] == 3 and jane["last"] >= jane["since"]  # two describes and a call; pings are not counted
    mine = next(c for name, c in clients.items() if name != "notebook of jane")
    assert "@" in mine["client"] or mine["client"]  # the default label: user@host


def test_clients_that_went_quiet_are_forgotten(served, monkeypatch):
    import flex.server as server_module

    _, server, remote = served
    address = f"tcp://127.0.0.1:{server.port}"
    with connect(address, timeout=3.0, client="short visit"):
        pass
    assert "short visit" in {c["client"] for c in remote.describe()["clients"]}
    monkeypatch.setattr(server_module, "CLIENT_WINDOW", 0.2)
    time.sleep(0.4)
    remote.describe()  # this request is itself recent
    assert "short visit" not in {c["client"] for c in remote.describe()["clients"]}


def test_a_refused_client_is_not_listed():
    from flex.protocols import ZMQInstrument, ZMQInstrumentError

    station = Station({"bench": Bench("bench")}, name="teststation")
    server = StationServer(station, token="s3cret")
    server.start()
    address = f"tcp://127.0.0.1:{server.port}"
    try:
        with ZMQInstrument("probe", address, timeout=3.0) as stranger:
            with pytest.raises(ZMQInstrumentError, match="Unauthorized"):
                stranger.call("describe", {"client": "stranger"})
        with connect(address, timeout=3.0, token="s3cret", client="member") as remote:
            assert {c["client"] for c in remote.describe()["clients"]} == {"member"}
    finally:
        server.stop()
        station.close()
