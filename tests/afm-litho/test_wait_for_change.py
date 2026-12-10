"""Blocking scan/write/approach never take the first stale poll for "done"."""
from contextlib import nullcontext

import pytest

from flex.inst.levylab.afm_litho import AFMLitho


class Fake(AFMLitho):
    """AFMLitho with the wire replaced by a scripted state sequence."""

    def __init__(self, states, status_run_id="old"):
        self.name = "fake"
        self.states = list(states)
        self.polls = 0
        self.status_run_id = status_run_id
        self.aborted = False

    def require_token(self):
        return "t"

    def heartbeat_context(self, period=None):
        return nullcontext(None)

    def start_scan(self, **params):
        return {"run_id": "scan-1", "est_s": 0}

    def get_state(self):
        self.polls += 1
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]

    def get_status(self):
        return {"run_id": self.status_run_id, "state": self.states[0]}

    def get_scan_result(self, run_id, inline=False):
        return {"completed": True, "aborted": False, "run_id": run_id}

    def abort(self, scope=None):
        self.aborted = True


def test_stale_idle_poll_is_not_done():
    fake = Fake(["idle", "scanning", "scanning", "idle"])
    res = fake.scan(poll=0)
    assert res["run_id"] == "scan-1"
    assert fake.polls == 4


def test_pass_never_seen_running_finishes_by_run_record():
    fake = Fake(["idle"], status_run_id="scan-1")
    assert fake.scan(poll=0)["completed"]


def test_timeout_still_fires():
    fake = Fake(["idle"], status_run_id="old")
    with pytest.raises(TimeoutError):
        fake.scan(poll=0.01, timeout=0.05)
    assert fake.aborted


def test_busy_state_timeout_fires():
    fake = Fake(["scanning"])
    with pytest.raises(TimeoutError):
        fake.scan(poll=0.01, timeout=0.05)


def test_approach_uses_busy_state_not_idle():
    class A(Fake):
        def start_approach(self, **params):
            return {"run_id": "ap-1", "est_s": 0}

        def get_status(self):
            return {"run_id": "old", "state": "engaged"}

    fake = A(["parked", "approaching", "engaged"])
    assert fake.approach(poll=0)["state"] == "engaged"
    assert fake.polls == 3
