"""Drivers and commands ported from FLEX v1 after the first v2 port: the Xeryon rotator,
the lock-in commands of Multichannel Lock-in v3.10, and the afm-litho driver's transport.

As in ``test_levylab_drivers.py``, each test asserts the exact JSON-RPC method name and
params that reach the app.
"""

import pytest

from flex.protocols.testing import FakeIFServer
from flex_drivers.levylab import capabilities
from flex_drivers.levylab.afm_litho import AFMLitho, read_address_for
from flex_drivers.levylab.lockin import Lockin
from flex_drivers.levylab.xeryon import Xeryon


def last(server):
    request = server.requests[-1]
    return request["method"], request["params"]


def methods(server, skip=("ACK",)):
    return [r["method"] for r in server.requests if r["method"] not in skip]


# -- Lockin -------------------------------------------------------------------

AO_CONFIGS = [
    {"Channel": 1, "Amplitude": 0.0, "Offset": 0.0, "Frequency": 13, "Enable?": False},
    {"Channel": 2, "Amplitude": 0.1, "Offset": 0.5, "Frequency": 17, "Enable?": True},
]


@pytest.fixture
def lockin_server():
    handlers = {
        "getAOconfig": lambda _: [dict(c) for c in AO_CONFIGS],
        "setAO": "ok",
        "getREFconfig": [{"Channel": 1, "Frequency": 13, "TC": 1e-3}],
        "setREF": "ok",
        "getInputOffset": [0.0, 0.1],
        "setInputOffset": "ok",
        "getOutputOffset": [0.0, 0.0],
        "setOutputOffset": "ok",
        "measureInputOffset": "ok",
        "getInputDAQ": ["Dev1/ai0"],
        "getOutputDAQ": ["Dev1/ao0"],
        "getLinkFrequency": {"Link": True, "Frequency": 13},
        "setLinkFrequency": "ok",
        "getSampling": {"Fs": 100000, "#s": 10000},
        "setSampling": "ok",
    }
    with FakeIFServer(handlers) as s:
        yield s


def test_lockin_ao_and_ref_configs(lockin_server):
    with Lockin(address=lockin_server.address) as li:
        assert li.get_ao_configs() == AO_CONFIGS
        assert last(lockin_server) == ("getAOconfig", {})
        li.set_ao_configs(AO_CONFIGS)
        assert last(lockin_server) == ("setAO", AO_CONFIGS)
        assert li.get_ref_configs() == [{"Channel": 1, "Frequency": 13, "TC": 1e-3}]
        assert last(lockin_server) == ("getREFconfig", {})
        ref = [
            {"Enable?": True, "Channel": 1, "Frequency": 13, "Phase": 0, "TC": 1e-3, "Roll-Off": 2}
        ]
        li.set_ref_configs(ref)
        assert last(lockin_server) == ("setREF", ref)


def test_lockin_single_channel_config(lockin_server):
    with Lockin(address=lockin_server.address) as li:
        assert li.get_ao_config(2) == AO_CONFIGS[1]
        assert li.get_ao_config(9) is None
        li.update_ao_config(2, Amplitude=0.2, **{"Enable?": False})
        method, params = last(lockin_server)
        assert method == "setAO"
        assert params[0] == AO_CONFIGS[0]  # other channels written back untouched
        assert params[1] == {**AO_CONFIGS[1], "Amplitude": 0.2, "Enable?": False}
        before = len(lockin_server.requests)
        with pytest.raises(ValueError, match="AO channel 9 not found"):
            li.update_ao_config(9, Amplitude=1)
        # the config was read, but nothing was written
        assert methods(lockin_server)[-1] == "getAOconfig"
        assert len(lockin_server.requests) == before + 1


def test_lockin_offsets_daq_link_and_sampling(lockin_server):
    with Lockin(address=lockin_server.address) as li:
        assert li.get_input_offset() == [0.0, 0.1]
        li.set_input_offset([0.0, 0.2])
        assert last(lockin_server) == ("setInputOffset", [0.0, 0.2])
        assert li.get_output_offset() == [0.0, 0.0]
        li.set_output_offset([0.1, 0.1])
        assert last(lockin_server) == ("setOutputOffset", [0.1, 0.1])
        assert li.get_input_daq() == ["Dev1/ai0"]
        assert last(lockin_server) == ("getInputDAQ", {})
        assert li.get_output_daq() == ["Dev1/ao0"]
        assert last(lockin_server) == ("getOutputDAQ", {})
        assert li.get_link_frequency() == {"Link": True, "Frequency": 13}
        li.set_link_frequency(17)
        assert last(lockin_server) == ("setLinkFrequency", {"Link": True, "Frequency": 17})
        li.set_link_frequency(17, link=False)
        assert last(lockin_server) == ("setLinkFrequency", {"Link": False, "Frequency": 17})
        assert li.get_sampling() == {"Fs": 100000, "#s": 10000}
        li.set_sampling(50000, 5000)
        assert last(lockin_server) == ("setSampling", {"Fs": 50000, "#s": 5000})


def test_lockin_measure_input_offset(lockin_server):
    with Lockin(address=lockin_server.address) as li:
        li.measure_input_offset("both")
        assert last(lockin_server) == (
            "measureInputOffset",
            {"buffers": 0, "settle": 2, "timeout": 5, "channels": [], "zero": "both"},
        )
        li.measure_input_offset("dc", channels=[1, 3], buffers=4, settle=1, timeout=9)
        assert last(lockin_server) == (
            "measureInputOffset",
            {"buffers": 4, "settle": 1, "timeout": 9, "channels": [1, 3], "zero": "dc"},
        )
        before = len(lockin_server.requests)
        with pytest.raises(ValueError, match="zero must be one of"):
            li.measure_input_offset("all")
        assert len(lockin_server.requests) == before


# -- Xeryon -------------------------------------------------------------------


class FakeRotator:
    """getAngle replies for a stage that takes ``moving_polls`` reads to arrive."""

    def __init__(self, angle=0.0, moving_polls=2):
        self.angle, self.target, self.left = angle, angle, 0
        self.moving_polls = moving_polls

    def get(self, _params):
        if self.left:
            self.left -= 1
            if not self.left:
                self.angle = self.target
            return {"angle": self.angle, "finished": self.left == 0}
        return {"angle": self.angle, "finished": True}

    def set(self, params):
        self.target, self.left = params["angle"], self.moving_polls
        return "ok"


@pytest.fixture
def rotator():
    stage = FakeRotator()
    with FakeIFServer({"getAngle": stage.get, "setAngle": stage.set, "setState": "ok"}) as s:
        s.stage = stage
        yield s


def test_xeryon_angle_commands(rotator):
    with Xeryon(address=rotator.address) as rot:
        assert rot.lv_class == "Inst.Xeryon-Rotator.lvclass"
        assert isinstance(rot, capabilities.Rotator)
        assert rot.get_angle_status() == {"angle": 0.0, "finished": True}
        assert last(rotator) == ("getAngle", {})
        assert rot.get_angle() == 0.0
        assert rot.parameters["angle"].unit == "deg"
        assert rot.parameters["angle"]() == 0.0
        rot.set_angle(45.0, 2.0)
        assert last(rotator) == ("setAngle", {"angle": 45.0, "rate": 2.0, "channel": 0})
        with pytest.raises(ValueError, match="requires a rate"):
            rot.set_angle(10.0)


def test_xeryon_state(rotator):
    with Xeryon(address=rotator.address) as rot:
        rot.set_state("Scan Left")
        assert last(rotator) == ("setState", ["Scan Left"])  # a bare list, as the app takes it
        rot.stop()
        assert last(rotator) == ("setState", ["Stop"])
        before = len(rotator.requests)
        with pytest.raises(ValueError, match="state must be one of"):
            rot.set_state("Spin")
        assert len(rotator.requests) == before


def test_xeryon_set_angle_and_wait(rotator):
    with Xeryon(address=rotator.address) as rot:
        rot.set_angle_and_wait(30.0, 5.0, poll=0.01)
        assert rotator.stage.angle == 30.0
        assert methods(rotator).count("setAngle") == 1
        rot.set_angle_and_wait(30.0, 5.0, poll=0.01)  # already there: no second move
        assert methods(rotator).count("setAngle") == 1


def test_xeryon_set_angle_and_wait_times_out(rotator):
    rotator.stage.moving_polls = 10**6
    with Xeryon(address=rotator.address) as rot, pytest.raises(TimeoutError, match="did not reach"):
        rot.set_angle_and_wait(30.0, 5.0, poll=0.01, timeout=0.2)


# -- AFMLitho -----------------------------------------------------------------
# The driver's behaviour is the afm-litho project's to test; these cover what the port to
# the v2 ZMQInstrument base could break: the two links, the bound-derived timeouts, and
# which socket each family of verbs uses.

CAPABILITIES = {"backend": "twin", "method_bounds": {"getState": 0.05, "withdraw": 6.5}}


@pytest.fixture
def afm_servers():
    command = FakeIFServer(
        {
            "acquireControl": lambda p: {"token": "tok-1", "deadman_s": p["deadman_s"]},
            "releaseControl": {"ok": True},
            "heartbeat": {"ok": True},
            "abort": {"ok": True},
            "safePark": {"ok": True},
            "withdraw": {"ok": True},
            "setMode": {"ok": True},
            "setZGain": {"ok": True},
        }
    )
    read = FakeIFServer(
        {
            "getCapabilities": CAPABILITIES,
            "getState": "idle",
            "getStatus": {"state": "idle", "backend": "twin"},
            "getTelemetry": {
                "x_um": 1.0,
                "y_um": 2.0,
                "defl_v": 0.1,
                "sum_v": None,
                "zdrive_v": -10.0,
                "age_s": 0.01,
            },
            "IDN": {
                "Manufacturer": "Levy Lab",
                "Model": "afm-litho",
                "Serial Number": "1",
                "Firmware": "0.9",
                "Backend": "twin",
            },
        }
    )
    try:
        yield command, read
    finally:
        command.stop()
        read.stop()


@pytest.fixture
def afm(afm_servers):
    command, read = afm_servers
    with AFMLitho("afm", command.address, read_address=read.address) as inst:
        yield inst


def test_afm_read_address_is_command_port_plus_one():
    assert read_address_for("tcp://localhost:29180") == "tcp://localhost:29181"


def test_afm_reads_go_to_the_read_socket(afm, afm_servers):
    command, read = afm_servers
    assert afm.lv_class is None
    assert afm.capabilities == CAPABILITIES
    assert afm.get_state() == "idle"
    assert afm.get_status()["backend"] == "twin"
    assert afm.parameters["x"]() == 1.0
    assert afm.parameters["zdrive"].unit == "V"
    assert afm.idn()["backend"] == "twin"
    assert {"getCapabilities", "getState", "getStatus", "getTelemetry", "IDN"} <= set(methods(read))
    assert methods(command) == []  # only the connect check reached the command socket


def test_afm_timeouts_follow_the_published_bounds(afm):
    assert afm.timeout_for("getState") == 1.0  # 0.05 s bound, floored at MIN_TIMEOUT
    assert afm.timeout_for("withdraw") == 7.0  # 6.5 s bound + margin
    assert afm.timeout_for("unpublished") == 5.0  # the instrument's own timeout


def test_afm_control_plane_uses_the_command_socket(afm, afm_servers):
    command, read = afm_servers
    with pytest.raises(RuntimeError, match="no control token held"):
        afm.set_mode("contact")
    afm.acquire_control("script", deadman_s=20)
    assert last(command) == (
        "acquireControl",
        {"client": "script", "deadman_s": 20.0, "withdraw_on_deadman": False},
    )
    assert afm.token == "tok-1"
    afm.heartbeat()
    assert last(command) == ("heartbeat", {"token": "tok-1"})
    afm.set_mode("contact")
    assert last(command) == ("setMode", {"token": "tok-1", "mode": "contact"})
    afm.set_zgain(1, 2)
    assert last(command) == ("setZGain", {"token": "tok-1", "pgain": 1.0, "igain": 2.0})
    afm.withdraw()
    assert last(command) == ("withdraw", {"token": "tok-1"})
    afm.safe_park()
    assert last(command) == ("safePark", {"reason": "script"})
    afm.abort()
    assert last(command) == ("abort", {})
    assert afm.release_control() == {"ok": True}
    assert last(command) == ("releaseControl", {"token": "tok-1"})
    assert afm.token is None
    assert not {"acquireControl", "setMode", "withdraw", "abort"} & set(methods(read))
