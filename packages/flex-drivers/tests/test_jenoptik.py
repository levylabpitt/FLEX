"""JenoptikSLM against a stand-in helper process (no 32-bit Python, DLL or hardware).

The stand-in speaks the real helper's protocol (one JSON object per line on stdin and
stdout) and appends every request it receives to a log file the tests read back.
"""

import json
import sys
import textwrap

import numpy as np
import pytest

import flex_drivers.jenoptik.slm as slm_module
from flex_drivers.jenoptik import MAX_LEVEL, N_PIXELS, JenoptikSLM, SLMError

FAKE_HELPER = textwrap.dedent('''
    import json, os, sys, time

    LOG = os.environ["FAKE_SLM_LOG"]
    MODE = os.environ.get("FAKE_SLM_MODE", "")
    DEVICES = json.loads(os.environ.get("FAKE_SLM_DEVICES", '["19980008664C20B1"]'))

    def send(obj):
        sys.stdout.write(json.dumps(obj) + "\\n")
        sys.stdout.flush()

    if MODE == "no-dll":
        send({"ok": False, "error": "startup: cannot load slms.dll"})
        sys.exit(0)
    send({"ok": True, "result": "ready"})
    high = {"A": False, "B": False}
    for line in sys.stdin:
        req = json.loads(line)
        with open(LOG, "a") as f:
            f.write(json.dumps(req) + "\\n")
        op, args = req["op"], req.get("args", [])
        if op == "quit":
            send({"ok": True, "result": None})
            break
        if op == "find":
            result = DEVICES
        elif op == "connect":
            result = args[0]
        elif op == "temperature":
            result = 25.5 if args[0] == "A" else 26.0
        elif op == "version":
            result = {"major": 1, "minor": 7, "date": "2019-03-01", "text": "fake"}
        elif op == "set_high_voltage":
            high[args[0]] = args[1]
            result = None
        elif op == "is_high_voltage":
            result = high[args[0]]
        elif op == "hang":
            time.sleep(60)
            result = None
        else:
            result = None
        send({"ok": True, "result": result})
''')


@pytest.fixture
def helper(tmp_path, monkeypatch):
    """Point the driver at the stand-in; returns a function reading the requests it got."""
    script = tmp_path / "fake_helper.py"
    script.write_text(FAKE_HELPER, encoding="utf-8")
    log = tmp_path / "requests.jsonl"
    monkeypatch.setattr(slm_module, "_SERVER", script)
    monkeypatch.setenv("FAKE_SLM_LOG", str(log))

    def requests():
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    return requests


def _open(**kwargs):
    return JenoptikSLM(python32=sys.executable, timeout=5, **kwargs)


@pytest.fixture
def slm(helper):
    device = _open()
    yield device
    device.close()


def test_connects_to_the_only_device_and_initialises(slm, helper):
    assert slm.guid == "19980008664C20B1"
    assert [r["op"] for r in helper()] == ["find", "connect", "init"]
    assert slm.idn() == {"vendor": "Jenoptik", "model": "SLM-S640d", "serial": "19980008664C20B1",
                         "firmware": "1.7 (2019-03-01)"}


def test_attaching_without_initialising(helper):
    device = _open(initialize=False)
    try:
        assert "init" not in [r["op"] for r in helper()]
    finally:
        device.close()


def test_guid_choice(helper, monkeypatch):
    monkeypatch.setenv("FAKE_SLM_DEVICES", '["AAAA000000000001", "BBBB000000000002"]')
    with pytest.raises(SLMError, match="Several SLMs attached"):
        _open()
    with pytest.raises(SLMError, match="No SLM with GUID CCCC"):
        _open(guid="cccc000000000003")
    device = _open(guid="0xbbbb000000000002")
    try:
        assert device.guid == "BBBB000000000002"
    finally:
        device.close()


def test_the_exact_requests_for_levels_and_voltage(slm, helper):
    a = np.linspace(0, MAX_LEVEL, N_PIXELS)
    b = np.full(N_PIXELS, 7.6)
    slm.set_levels(a, b)
    slm.direct("B", 4095)
    slm.direct_stripe("A", 0, 12)
    slm.set_high_voltage("A", True)
    sent = helper()[3:]
    assert sent[0] == {"op": "direct_pattern", "args": ["A", np.rint(a).astype(int).tolist()]}
    assert sent[1] == {"op": "direct_pattern", "args": ["B", [8] * N_PIXELS]}
    assert sent[2:] == [{"op": "direct", "args": ["B", 4095]},
                        {"op": "direct_stripe", "args": ["A", 1, 12]},  # the device counts from 1
                        {"op": "set_high_voltage", "args": ["A", True]}]
    assert slm.is_high_voltage("A") is True and slm.is_high_voltage("B") is False


@pytest.mark.parametrize("bad", [
    lambda s: s.direct("A", 4096),
    lambda s: s.direct("A", -1),
    lambda s: s.direct("C", 0),
    lambda s: s.direct_stripe("A", 640, 0),
    lambda s: s.set_high_voltage("a", True),
    lambda s: s.temperature("C"),
    lambda s: s.set_levels(np.zeros(N_PIXELS), np.full(N_PIXELS, 5000)),  # B bad: A not written either
    lambda s: s.set_levels(np.zeros(639), np.zeros(N_PIXELS)),
    lambda s: s.direct_pattern("A", np.full(N_PIXELS, np.nan)),
    lambda s: s.write_pattern("B", 1, np.full(N_PIXELS, -3)),
])
def test_out_of_range_values_never_reach_the_device(slm, helper, bad):
    before = len(helper())
    with pytest.raises(ValueError):
        bad(slm)
    assert len(helper()) == before


def test_temperature_parameters(slm):
    assert slm.temperature_a() == 25.5 and slm.temperature_b() == 26.0
    assert slm.parameters["temperature_a"].unit == "°C"


def test_safe_state_is_init(slm, helper):
    slm.direct("A", 2000)
    slm.make_safe()
    assert helper()[-1] == {"op": "init", "args": []}


def test_reads_and_writes_as_a_station_sees_them(slm):
    ops = slm.methods()
    for name in ("version", "config", "temperature", "is_high_voltage", "adc", "find_devices", "get_pattern"):
        assert ops[name]["read"] is True, name
    for name in ("init", "direct", "direct_stripe", "direct_pattern", "set_levels", "set_high_voltage", "text"):
        assert ops[name]["read"] is False, name
    assert ops["direct_stripe"]["limits"] == {"display": {"one_of": ["A", "B"]},
                                              "stripe": {"min": 0, "max": 639},
                                              "value": {"min": 0, "max": 4095}}


def test_close_stops_the_helper(slm, helper):
    proc = slm._proc
    slm.close()
    assert proc.poll() is not None
    assert helper()[-1]["op"] == "quit"
    slm.close()  # again: nothing to do
    with pytest.raises(SLMError, match="exited"):
        slm.version()


def test_a_failed_start_leaves_no_process(helper, monkeypatch):
    started = []
    real_popen = slm_module.subprocess.Popen

    def popen(*args, **kwargs):
        started.append(real_popen(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(slm_module.subprocess, "Popen", popen)
    monkeypatch.setenv("FAKE_SLM_DEVICES", "[]")
    with pytest.raises(SLMError, match="No SLM found"):
        _open()
    monkeypatch.setenv("FAKE_SLM_MODE", "no-dll")
    with pytest.raises(SLMError, match="cannot load slms.dll"):
        _open()
    assert len(started) == 2 and all(p.poll() is not None for p in started)


def test_a_hung_helper_is_stopped_rather_than_answering_the_next_request(slm):
    slm._timeout = 0.5
    with pytest.raises(SLMError, match="No reply"):
        slm._call("hang")
    with pytest.raises(SLMError, match="exited"):
        slm.version()
