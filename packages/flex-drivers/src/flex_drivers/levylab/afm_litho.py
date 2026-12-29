"""Driver for the Levy Lab conductive-AFM lithography service (``afm-litho``).

The service speaks JSON-RPC on two ZMQ sockets: 29180 for commands (one at a time) and
29181 for reads only, so polling never waits behind a command. The driver keeps a link
to each. The wire is described in ``docs/FLEX_PROVIDER.md`` of the afm-litho repo.

Moving the tip or writing needs a control token (:meth:`AFMLitho.acquire_control`, or
:meth:`AFMLitho.session`). Stopping never does: ``abort``, ``safe_park``, ``withdraw``
and ``abort_write`` always work.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from flex.protocols import ZMQInstrument, ZMQInstrumentError

#: Added to a method's published ``bound_s`` to get its timeout.
TIMEOUT_MARGIN = 0.5

#: No derived timeout is shorter than this.
MIN_TIMEOUT = 1.0

#: How often ``auto_decimate=True`` re-asks with the provider's ``required_decimate``.
MAX_DECIMATE_ATTEMPTS = 4

#: Invalid params; also an inline result over ``inline_cap_bytes``.
INVALID_PARAMS = -32602

#: Longest sleep on a run's ``est_s`` before the first poll.
PRE_POLL_SLEEP_CAP = 2.0

#: How long to wait for a run's record to settle (``completed`` or ``aborted``) after the
#: state left busy: the provider writes the record a moment later.
SETTLE_CAP_S = 10.0
SETTLE_POLL_S = 0.2

# Error codes, raised as the exceptions below.
CONTROL_REVOKED = -32011   #: the token WAS ours and is not any more
CONTROL_REQUIRED = -32030  #: no token, or one this service never issued
CONTROL_HELD = -32040      #: someone else is the commander right now

BACKEND_MISMATCH = -32010  #: a mutating verb on a hardware station with no live bridge
BUSY = -32020              #: a start verb arrived while another run holds the claim
REFUSED = -32021           #: a STATE refusal (e.g. setMode with the tip engaged)

#: What a relative engage resolved to; :meth:`AFMLitho.approach` adds these to its status.
APPROACH_RESOLUTION_KEYS = ("free_air_v", "setpoint_relative_v", "setpoint",
                            "sum_v", "park_z_v", "free_air_settle_s", "mode",
                            "baseline_check")

#: A relative engage's reply must have these, or the provider ignored the offset.
APPROACH_RELATIVE_REQUIRED_KEYS = ("free_air_v", "setpoint", "setpoint_relative_v")

#: ``Refused`` reasons that mean stop, not retry: the tip is not where the free-air
#: baseline assumed.
HARD_STOP_REFUSALS = ("tip_not_parked", "free_air_jump")

#: Catches a typo in ``setpoint_relative_v`` before it is sent; the provider has the real limit.
SETPOINT_RELATIVE_MAX_V = 2.0

#: ``readDeflection`` states in which the deflection is not a free-air baseline.
TIP_NOT_WITHDRAWN_STATES = ("engaged", "approaching", "scanning", "writing")

#: Verbs the provider names but does not implement.
RESERVED_VERBS = (
    "startMeasure",
    "executePass",
)


class ControlHeld(ZMQInstrumentError):
    """-32040: someone else has control; ``data["holder"]`` says who."""

    def __init__(self, message: str, code: int = CONTROL_HELD, data: Any = None):
        super().__init__(message, code=code, data=data)


class ControlRevoked(ZMQInstrumentError):
    """-32011: the token is no longer ours: an operator took over, or the dead-man expired.
    Do not re-acquire blindly, someone may be at the panel.
    """

    def __init__(self, message: str, code: int = CONTROL_REVOKED, data: Any = None):
        super().__init__(message, code=code, data=data)


class ControlRequired(ZMQInstrumentError):
    """-32030: no valid token. Call :meth:`AFMLitho.acquire_control` first."""

    def __init__(self, message: str, code: int = CONTROL_REQUIRED, data: Any = None):
        super().__init__(message, code=code, data=data)


class BackendMismatch(ZMQInstrumentError):
    """-32010: the station is set up as hardware but its bridge is not live, or the verb
    does not exist on the twin (``setZGain``).
    """

    def __init__(self, message: str, code: int = BACKEND_MISMATCH, data: Any = None):
        super().__init__(message, code=code, data=data)


class Busy(ZMQInstrumentError):
    """-32020: another run is in progress (``.run_id``). Nothing is queued; retry later."""

    def __init__(self, message: str, code: int = BUSY, data: Any = None):
        super().__init__(message, code=code, data=data)

    @property
    def run_id(self) -> str | None:
        return self.data.get("run_id") if isinstance(self.data, dict) else None


class Refused(ZMQInstrumentError):
    """-32021: not allowed in this state (``.reason``), e.g. ``setMode`` with the tip down.
    Retrying does not help; changing the state does, usually with ``withdraw``.
    """

    def __init__(self, message: str, code: int = REFUSED, data: Any = None):
        super().__init__(message, code=code, data=data)

    @property
    def reason(self) -> str | None:
        return self.data.get("reason") if isinstance(self.data, dict) else None


class PatternTooLarge(ZMQInstrumentError):
    """``loadPattern`` refused objects over a size cap (``.objects``: name, points, cap).
    The current provider has no size cap and chains big objects instead.
    """

    def __init__(self, message: str, code: int = INVALID_PARAMS, data: Any = None):
        super().__init__(message, code=code, data=data)

    @property
    def objects(self) -> list[dict[str, Any]]:
        if not isinstance(self.data, dict):
            return []
        return self.data.get("objects_over_cap") or []


class ProviderLacksCapability(RuntimeError):
    """The provider ignored ``setpoint_relative_v``, so the tip may be engaging at its
    default absolute setpoint. :meth:`AFMLitho.start_approach` withdraws before raising this.
    """


#: Error code -> exception. The code stays available as ``.code``.
_MAPPED_ERROR_TYPES: dict[int, type[ZMQInstrumentError]] = {
    CONTROL_HELD: ControlHeld,
    CONTROL_REVOKED: ControlRevoked,
    CONTROL_REQUIRED: ControlRequired,
    BACKEND_MISMATCH: BackendMismatch,
    BUSY: Busy,
    REFUSED: Refused,
}


#: The object kinds :meth:`AFMLitho.load_pattern` accepts.
OBJECT_KINDS = ("chiral", "region")

#: The two senses of a chiral wire. Which physical chirality each one is, is not confirmed.
HANDS = (1, -1)


def _finite(value: Any, what: str) -> float:
    """``value`` as a finite float, or a ``ValueError`` naming the field."""
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a number, got {value!r}") from None
    if math.isnan(out) or math.isinf(out):
        raise ValueError(f"{what} must be finite, got {value!r}")
    return out


def _positive(value: Any, what: str) -> float:
    out = _finite(value, what)
    if out <= 0:
        raise ValueError(f"{what} must be > 0, got {out!r}")
    return out


def _hand(hand: Any) -> int:
    """``hand`` as 1 or -1. Bools are refused, since ``True == 1``."""
    if isinstance(hand, bool):
        raise ValueError(f"hand must be 1 or -1, not a bool ({hand!r})")
    try:
        out = int(hand)
    except (TypeError, ValueError):
        raise ValueError(f"hand must be 1 or -1, got {hand!r}") from None
    if out not in HANDS:
        raise ValueError(f"hand must be 1 or -1, got {hand!r}")
    return out


def _points_um(points: Any) -> list[list[float]]:
    """Check an ``[[x, y], ...]`` line: at least two finite points."""
    if isinstance(points, (str, bytes)) or not isinstance(points, Iterable):
        raise ValueError(f"points_um must be a sequence of [x, y] pairs, got {points!r}")
    out: list[list[float]] = []
    for i, point in enumerate(points):
        if isinstance(point, (str, bytes)) or not isinstance(point, Iterable):
            raise ValueError(f"points_um[{i}] must be an [x, y] pair, got {point!r}")
        pair = list(point)
        if len(pair) != 2:
            raise ValueError(
                f"points_um[{i}] must be an [x, y] pair, got {len(pair)} value(s)"
            )
        out.append([_finite(pair[0], f"points_um[{i}][0]"),
                    _finite(pair[1], f"points_um[{i}][1]")])
    if len(out) < 2:
        raise ValueError(f"points_um needs at least 2 points, got {len(out)}")
    return out


def chiral_spec(
    *,
    points_um: Any,
    lambda_um: float,
    y_amp_um: float,
    v0: float,
    v_k: float,
    phase_deg: float,
    hand: int = 1,
    name: str | None = None,
    speed_um_s: float | None = None,
) -> dict[str, Any]:
    """A chiral wire for :meth:`AFMLitho.load_pattern`: a centre line in um with a
    transverse modulation (wavelength, amplitude, phase) and a tip bias ``v0 + v_k *
    modulation``.

    ``hand`` (1 or -1) picks the sense of the modulation. Which of them is physically
    right-handed is NOT confirmed: record it with every result and check it against a
    written wire before concluding anything about handedness.
    """
    y_amp = _finite(y_amp_um, "y_amp_um")
    if y_amp < 0:
        raise ValueError(f"y_amp_um must be >= 0, got {y_amp!r}")
    spec: dict[str, Any] = {
        "kind": "chiral",
        "points_um": _points_um(points_um),
        "lambda_um": _positive(lambda_um, "lambda_um"),
        "y_amp_um": y_amp,
        "v0": _finite(v0, "v0"),
        "v_k": _finite(v_k, "v_k"),
        "phase_deg": _finite(phase_deg, "phase_deg"),
        "hand": _hand(hand),
    }
    if name is not None:
        spec["name"] = str(name)
    if speed_um_s is not None:
        spec["speed_um_s"] = _positive(speed_um_s, "speed_um_s")
    return spec


def rect_spec(
    *,
    x_um: float,
    y_um: float,
    w_um: float,
    h_um: float,
    pitch_um: float,
    voltage: float,
    name: str | None = None,
    fill: str | None = None,
    speed_um_s: float | None = None,
) -> dict[str, Any]:
    """A raster-filled rectangle (um) for :meth:`AFMLitho.load_pattern`. With a negative
    ``voltage`` it erases.

    ``pitch_um`` is the line spacing, at most half the shorter side. Keep it below the
    width of a written line (0.05 to 0.1 um), or the area is striped rather than filled.
    """
    spec: dict[str, Any] = {
        "kind": "region",
        "shape": "rect",
        "x_um": _finite(x_um, "x_um"),
        "y_um": _finite(y_um, "y_um"),
        "w_um": _positive(w_um, "w_um"),
        "h_um": _positive(h_um, "h_um"),
        "pitch_um": _positive(pitch_um, "pitch_um"),
        "voltage": _finite(voltage, "voltage"),
    }
    limit = min(spec["w_um"], spec["h_um"]) / 2
    if spec["pitch_um"] > limit:
        raise ValueError(
            f"pitch_um {spec['pitch_um']} is over half the shorter side of the "
            f"{spec['w_um']} x {spec['h_um']} um region ({limit}): that raster "
            f"does not fill the rectangle, it stripes it"
        )
    if name is not None:
        spec["name"] = str(name)
    if fill is not None:
        spec["fill"] = str(fill)
    if speed_um_s is not None:
        spec["speed_um_s"] = _positive(speed_um_s, "speed_um_s")
    return spec


def validate_object_spec(spec: Any) -> dict[str, Any]:
    """Check one object spec and return it normalized. Unknown keys are refused."""
    if not isinstance(spec, dict):
        raise ValueError(f"an object spec must be a dict, got {type(spec).__name__}")
    kind = spec.get("kind")
    if kind not in OBJECT_KINDS:
        raise ValueError(f"object spec kind must be one of {OBJECT_KINDS}, got {kind!r}")
    if kind == "region" and spec.get("shape", "rect") != "rect":
        raise ValueError(f"the only region shape this driver builds is 'rect', "
                         f"got {spec['shape']!r}")
    builder = chiral_spec if kind == "chiral" else rect_spec
    fields = {k: v for k, v in spec.items() if k not in ("kind", "shape")}
    try:
        return builder(**fields)
    except TypeError as e:  # an unknown / missing key, named by Python itself
        raise ValueError(f"invalid {kind} object spec: {e}") from None


def read_address_for(address: str) -> str:
    """The read endpoint of a command endpoint: always the next port."""
    parts = urlsplit(address)
    if parts.port is None:
        raise ValueError(f"cannot derive a read address from {address!r}: no port")
    if not 1 <= parts.port + 1 <= 65535:
        raise ValueError(
            f"cannot derive a read address from {address!r}: port {parts.port} + 1 "
            f"is not a port. Give read_address explicitly."
        )
    host = parts.hostname or "localhost"
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    return urlunsplit((parts.scheme, f"{host}:{parts.port + 1}", "", "", ""))


class AFMLitho(ZMQInstrument):
    """Levy Lab conductive-AFM lithography service (``afm-litho``).

    Args:
        name: FLEX instrument name.
        address: the command endpoint, default port 29180.
        read_address: the read-only endpoint; default ``address`` port + 1.
        timeout: for methods whose duration the provider does not publish. The others use
            the published bound.

    Other keywords go to both links.
    """

    #: Not a LabVIEW Instrument-Framework app -- there is no lvclass.
    lv_class = None

    def __init__(
        self,
        name: str = "afm",
        address: str = "tcp://localhost:29180",
        *,
        read_address: str | None = None,
        timeout: float | None = None,
        **kwargs: Any,
    ):
        if timeout is None:
            super().__init__(name, address, **kwargs)
        else:
            super().__init__(name, address, timeout=timeout, **kwargs)

        self._read_address = read_address or read_address_for(address)
        try:
            self._read = ZMQInstrument(f"{name}_read", self._read_address,
                                       timeout=self._timeout, **kwargs)
        except Exception:
            # a half-open instrument would poll a socket that is not there
            self.close()
            raise

        # An old provider without capabilities still works, with the default timeout.
        self._capabilities: dict[str, Any] = {}
        try:
            self._capabilities = self._read.call("getCapabilities") or {}
        except Exception as e:  # noqa: BLE001 - never fatal
            self.log.warning("getCapabilities failed; using default timeouts: %s", e)
        self._bounds: dict[str, float] = dict(self._capabilities.get("method_bounds") or {})
        self._check_read_port()

        # set by acquire_control(), cleared by release_control()
        self._token: str | None = None
        self._deadman_s: float | None = None
        self.log.info("Connected: %s (read %s), backend=%s", address, self._read_address,
                      self._capabilities.get("backend", "unknown"))

        self.add_parameter("state", getter=self.get_state, doc="AFM state machine state")
        self.add_parameter("backend", getter=lambda: self.get_status()["backend"],
                           doc="hardware | twin | disconnected, from the live bridge")
        self.add_parameter("x", getter=lambda: self.get_telemetry()["x_um"], unit="um",
                           doc="Tip X from the last cached telemetry frame")
        self.add_parameter("y", getter=lambda: self.get_telemetry()["y_um"], unit="um",
                           doc="Tip Y from the last cached telemetry frame")
        self.add_parameter("deflection", getter=lambda: self.get_telemetry()["defl_v"],
                           unit="V", doc="Cantilever deflection")
        self.add_parameter("sum", getter=lambda: self.get_telemetry()["sum_v"], unit="V",
                           doc="Detector sum (null on the twin: it models no detector)")
        self.add_parameter("zdrive", getter=lambda: self.get_telemetry()["zdrive_v"],
                           unit="V", doc="Z drive output")

    # -- transport ------------------------------------------------------------

    @property
    def read_address(self) -> str:
        """The read-only endpoint this driver polls."""
        return self._read_address

    @property
    def capabilities(self) -> dict[str, Any]:
        """The ``getCapabilities`` block, read once on connect."""
        return self._capabilities

    def timeout_for(self, method: str) -> float:
        """The timeout for a wire method: its published bound plus a margin, or the configured
        ``timeout`` if none is published.
        """
        bound = self._bounds.get(method)
        derived = self._timeout if bound is None else float(bound) + TIMEOUT_MARGIN
        return max(derived, MIN_TIMEOUT)

    def _check_read_port(self) -> None:
        """Warn if the provider bound another read port than the one used here. Only a warning:
        through a tunnel the ports differ legitimately.
        """
        published = (self._capabilities.get("ports") or {}).get("read")
        if published is None:
            return
        try:
            ours = urlsplit(self._read_address).port
        except ValueError:
            ours = None
        if ours is not None and ours != published:
            self.log.warning(
                "read socket mismatch: polling %s but the provider says it bound "
                "port %s (fine for a tunnel; otherwise the address is wrong)",
                self._read_address, published,
            )

    def _read_call(self, method: str, params: Any = None) -> Any:
        """One read, on the read-only socket."""
        return self._read.call(method, params, timeout=self.timeout_for(method))

    def _command_call(self, method: str, params: Any = None, timeout: float | None = None) -> Any:
        """One call on the command socket; known error codes become the exceptions above."""
        try:
            to = timeout if timeout is not None else self.timeout_for(method)
            return self.call(method, params, timeout=to)
        except ZMQInstrumentError as e:
            exc_type = _MAPPED_ERROR_TYPES.get(e.code)
            if exc_type is None:
                raise
            raise exc_type(str(e), code=e.code, data=e.data) from e

    def close(self) -> None:
        """Close both links, the command link even if closing the read link fails."""
        read = getattr(self, "_read", None)
        try:
            if read is not None:
                read.close()
        finally:
            super().close()

    # -- built-ins ------------------------------------------------------------

    def ack(self) -> str:
        """``ACK`` on the command socket."""
        return self._command_call("ACK")

    def idn(self) -> dict[str, str | None]:
        """Identity, plus ``backend``: ``hardware``, ``twin`` or ``disconnected``, from the live
        bridge. Check it before writing.
        """
        result = self._read_call("IDN")
        if not isinstance(result, dict):
            return {"vendor": None, "model": str(result), "serial": None,
                    "firmware": None, "backend": None}
        return {
            "vendor": result.get("Manufacturer"),
            "model": result.get("Model") or type(self).__name__,
            "serial": result.get("Serial Number"),
            "firmware": result.get("Firmware"),
            "backend": result.get("Backend"),
        }

    def help(self, command: str | None = None) -> Any:
        """The provider's own method list, or one method's card."""
        return self._read_call("HELP", {"command": command} if command else None)

    # -- state and status (read socket) --------------------------------------

    def get_state(self) -> str:
        """``disconnected``, ``idle``, ``approaching``, ``engaged``, ``scanning``, ``writing``,
        ``measuring``, ``parked`` or ``fault``. Fast, also during a run.
        """
        return self._read_call("getState")

    def get_status(self) -> dict[str, Any]:
        """State, the run in progress and its progress, safe-park and bridge blocks."""
        return self._read_call("getStatus")

    def get_capabilities(self) -> dict[str, Any]:
        """Read the capabilities from the provider again."""
        return self._read_call("getCapabilities")

    def get_telemetry(self) -> dict[str, Any]:
        """The last cached telemetry frame. A growing ``age_s`` means the bridge is frozen."""
        return self._read_call("getTelemetry")

    def get_pattern(self) -> dict[str, Any]:
        """The loaded design: per object its point count, ``strokes`` (continuous tip paths) and
        ``segments`` (out-waves fired).
        """
        return self._read_call("getPattern")

    def get_written(self) -> dict[str, Any]:
        """What this session has written, one entry per stroke."""
        return self._read_call("getWritten")

    # -- terminal run records -------------------------------------------------

    @staticmethod
    def _result_params(run_id: str | None, inline: bool, decimate: int | None) -> dict[str, Any]:
        """Only the keys that were asked for, so the provider's defaults apply to the rest."""
        params: dict[str, Any] = {}
        if run_id is not None:
            params["run_id"] = run_id
        if inline:
            params["inline"] = True
        if decimate is not None:
            params["decimate"] = decimate
        return params

    def _get_result(
        self,
        method: str,
        run_id: str | None,
        inline: bool,
        decimate: int | None,
        auto_decimate: bool,
    ) -> dict[str, Any]:
        params = self._result_params(run_id, inline, decimate)
        if not auto_decimate:
            return self._read_call(method, params)
        return self._with_auto_decimate(method, run_id, inline, decimate)

    def _with_auto_decimate(
        self, method: str, run_id: str | None, inline: bool, decimate: int | None
    ) -> dict[str, Any]:
        """Re-ask with the provider's ``required_decimate`` until the reply fits. The provider
        refuses an oversized reply rather than shortening it.
        """
        for _ in range(MAX_DECIMATE_ATTEMPTS):
            try:
                return self._read_call(method, self._result_params(run_id, inline, decimate))
            except ZMQInstrumentError as e:
                data = e.data if isinstance(e.data, dict) else {}
                required = data.get("required_decimate")
                if e.code != INVALID_PARAMS or required is None:
                    raise
                try:
                    required = int(required)
                except (TypeError, ValueError):
                    # a nonsense required_decimate is the provider's problem;
                    # surface ITS error, not a ValueError from this line
                    raise e from None
                if required < 1 or (decimate is not None and required <= decimate):
                    raise  # would re-send the same request: not a retry, a loop
                self.log.info("%s over the inline cap; retrying at decimate=%s", method, required)
                decimate = required
        raise RuntimeError(
            f"{self.name}: {method} still over the inline cap after "
            f"{MAX_DECIMATE_ATTEMPTS} attempts (last decimate={decimate})"
        )

    def get_scan_result(
        self,
        run_id: str | None = None,
        *,
        inline: bool = False,
        decimate: int | None = None,
        auto_decimate: bool = False,
    ) -> dict[str, Any]:
        """The record of a scan (the last one if ``run_id`` is omitted).

        Check ``aborted``, not ``completed``: a stopped scan still saves a valid, shorter
        frame, so both can be true. ``inline=True`` puts the arrays in ``data``;
        ``decimate=N`` adds a reduced ``preview``; ``auto_decimate=True`` picks a decimation
        that fits the 2 MB limit.
        """
        return self._get_result("getScanResult", run_id, inline, decimate, auto_decimate)

    def get_write_result(
        self,
        run_id: str | None = None,
        *,
        inline: bool = False,
        decimate: int | None = None,
        auto_decimate: bool = False,
    ) -> dict[str, Any]:
        """The record of a write, see :meth:`get_scan_result`. ``inline=True`` adds ``trace``:
        the written path in um with the tip voltage along it, per object. It is kept for the
        last 8 runs and survives :meth:`abort_write`.
        """
        return self._get_result("getWriteResult", run_id, inline, decimate, auto_decimate)

    def get_measure_result(
        self,
        run_id: str | None = None,
        *,
        inline: bool = False,
        decimate: int | None = None,
        auto_decimate: bool = False,
    ) -> dict[str, Any]:
        """The record of a measure run, see :meth:`get_scan_result`."""
        return self._get_result("getMeasureResult", run_id, inline, decimate, auto_decimate)

    # -- control (command socket only) ----------------------------------------

    @property
    def token(self) -> str | None:
        """The control token this instance currently holds, or ``None``."""
        return self._token

    def require_token(self) -> str:
        """The held token, or a ``RuntimeError``. Control is never taken silently: a script that
        moves the tip has to ask for it. (The v1 driver acquires it here; this one must not.)
        """
        if self._token is None:
            raise RuntimeError(
                f"{self.name}: no control token held -- call acquire_control() first"
            )
        return self._token

    def acquire_control(
        self, client: str, *, deadman_s: float = 30, withdraw_on_deadman: bool = False
    ) -> dict[str, Any]:
        """Take control and keep the token. Raises :class:`ControlHeld` if someone else has it.

        The dead-man parks the tip after ``deadman_s`` (5 to 300) without a command or
        heartbeat; it cannot be turned off.
        """
        params = {
            "client": client,
            "deadman_s": float(deadman_s),
            "withdraw_on_deadman": bool(withdraw_on_deadman),
        }
        result = self._command_call("acquireControl", params)
        self._token = result.get("token")
        self._deadman_s = result.get("deadman_s", deadman_s)
        return result

    def release_control(self, token: str | None = None) -> dict[str, Any]:
        """Give up control. Never raises, so it is safe in a ``finally``; the local token is
        cleared even if the call failed.
        """
        tok = token if token is not None else self._token
        try:
            return self._command_call("releaseControl", {"token": tok})
        except Exception as e:  # noqa: BLE001 - a cleanup call must not throw
            return {"ok": False, "stale": True, "error": repr(e)}
        finally:
            self._token = None

    def heartbeat(
        self, token: str | None = None, *, timeout: float | None = None
    ) -> dict[str, Any]:
        """Refresh the dead-man. Raises :class:`ControlRevoked` if control was lost; do not
        re-acquire blindly then.
        """
        tok = token if token is not None else self.require_token()
        return self._command_call("heartbeat", {"token": tok}, timeout=timeout)

    def abort(self, scope: str | None = None) -> dict[str, Any]:
        """Emergency stop, no token needed: stops whatever is running and retracts the tip, with
        the retract verified. ``scope`` is only recorded; it always stops everything.
        """
        params = {}
        if scope is not None:
            params["scope"] = scope
        return self._command_call("abort", params)

    def safe_park(self, reason: str = "script") -> dict[str, Any]:
        """Verified retract, no token needed. Same as :meth:`abort`, for when nothing is running."""
        return self._command_call("safePark", {"reason": reason})

    def heartbeat_context(self, period: float | None = None) -> Heartbeat:
        """Keep control during a blocking call to something else. Needs a held token. ``period``
        defaults to a third of the dead-man time::

            with afm.heartbeat_context():
                lockin.lockin_sweep(config, timeout=120)
        """
        self.require_token()
        if period is None:
            period = (self._deadman_s or 30.0) / 3
        return Heartbeat(self, period=period)

    # -- approach and scan (command socket unless noted) ----------------------

    def get_mode(self) -> dict[str, Any]:
        """``{mode, engaged, gate, backend}``, from the read socket. ``mode`` is None until it
        was first set.
        """
        return self._read_call("getMode")

    def read_deflection(self) -> dict[str, Any]:
        """A fresh deflection reading ``{defl_v, tip_state, mode, fresh, backend}``; no token
        needed and nothing moves.

        It is a free-air baseline only if ``tip_state`` is ``withdrawn`` or ``parked``.
        :meth:`get_telemetry` has a cached value that may predate the withdraw.
        """
        return self._command_call("readDeflection", {})

    def set_mode(self, mode: str) -> dict[str, Any]:
        """Switch between contact and AC. Refused with the tip down, since the switch does not
        withdraw: call :meth:`withdraw` first. The slowest call here.
        """
        token = self.require_token()
        return self._command_call("setMode", {"token": token, "mode": mode})

    def start_approach(
        self,
        *,
        setpoint: float | None = None,
        setpoint_relative_v: float | None = None,
        pgain: float | None = None,
        igain: float | None = None,
        settle_s: float | None = None,
        mode: str | None = None,
    ) -> dict[str, Any]:
        """Start a fine engage and return ``{run_id, est_s, state}``. The state is
        ``approaching``, then ``engaged``, or ``parked`` if it failed. :meth:`approach` does
        this and waits.

        Give an absolute ``setpoint`` or ``setpoint_relative_v``, not both. The relative one
        (above 0, at most ``SETPOINT_RELATIVE_MAX_V``) is an offset above the free-air
        deflection, which the provider reads fresh; it needs contact mode and the tip
        withdrawn. The reply gives ``free_air_v``, the resolved ``setpoint`` and
        ``baseline_check`` (``none`` if there was no earlier baseline to compare with). If the
        reply lacks the resolved values the provider ignored the offset: the tip is withdrawn
        and :class:`ProviderLacksCapability` raised.

        Refusals carry a ``.reason``: ``engaged``, ``mode``, ``tip_not_parked`` (the last
        retract was not verified), ``free_air_jump`` (the baseline moved too much),
        ``sum_lost``, ``sum_read_failed``, ``free_air_unstable``, ``read_failed`` or
        ``setpoint_over_sum``. Do not retry after :data:`HARD_STOP_REFUSALS`: withdraw, check
        that the reply says ``verified``, and look at the instrument.
        """
        if setpoint is not None and setpoint_relative_v is not None:
            raise ValueError(
                f"{self.name}: start_approach takes setpoint= OR "
                f"setpoint_relative_v=, not both -- an absolute setpoint and an "
                f"offset above free air are two different engages"
            )
        if setpoint_relative_v is not None:
            offset = _finite(setpoint_relative_v, "setpoint_relative_v")
            if not 0 < offset <= SETPOINT_RELATIVE_MAX_V:
                raise ValueError(
                    f"{self.name}: setpoint_relative_v must be > 0 and <= "
                    f"{SETPOINT_RELATIVE_MAX_V} V (the offset ABOVE free air that "
                    f"becomes the engage force), got {setpoint_relative_v!r}"
                )
        token = self.require_token()
        params: dict[str, Any] = {"token": token}
        if setpoint is not None:
            params["setpoint"] = float(setpoint)
        if setpoint_relative_v is not None:
            params["setpoint_relative_v"] = float(setpoint_relative_v)
        if pgain is not None:
            params["pgain"] = float(pgain)
        if igain is not None:
            params["igain"] = float(igain)
        if settle_s is not None:
            params["settle_s"] = float(settle_s)
        if mode is not None:
            params["mode"] = mode
        result = self._command_call("startApproach", params)
        if setpoint_relative_v is not None:
            missing = [key for key in APPROACH_RELATIVE_REQUIRED_KEYS if key not in result]
            if missing:
                self.withdraw()
                raise ProviderLacksCapability(
                    f"{self.name}: startApproach(setpoint_relative_v={setpoint_relative_v!r}) "
                    f"reply is missing {missing} -- this provider does not implement "
                    f"relative setpoints; use setpoint= or run a provider that does"
                )
        return result

    def withdraw(self) -> dict[str, Any]:
        """Retract the tip, from any state and without a token. Blocks for about 6.5 s."""
        params: dict[str, Any] = {"token": self._token} if self._token is not None else {}
        return self._command_call("withdraw", params)

    def set_zgain(self, pgain: float, igain: float) -> dict[str, Any]:
        """Change the running Z loop's P and I gains without withdrawing. Hardware only."""
        token = self.require_token()
        return self._command_call(
            "setZGain", {"token": token, "pgain": float(pgain), "igain": float(igain)}
        )

    _SCAN_REQUIRED: tuple[str, ...] = (
        "size_um", "pixels", "lines", "line_rate_hz", "x_offset_um", "y_offset_um",
    )
    #: ``setpoint``, ``pgain`` and ``igain`` need ``engage=True``; the provider refuses them without.
    _SCAN_OPTIONAL: tuple[str, ...] = (
        "angle_deg", "direction", "trace_retrace", "mode", "setpoint", "engage", "chained",
        "pgain", "igain",
    )

    def start_scan(self, **params: Any) -> dict[str, Any]:
        """Start a raster and return ``{run_id, est_s, state, backend, config}``. :meth:`scan`
        does this, waits and returns the result.

        Required: ``size_um``, ``pixels``, ``lines``, ``line_rate_hz``, ``x_offset_um``,
        ``y_offset_um``. Optional: ``angle_deg``, ``direction``, ``trace_retrace``, ``mode``,
        ``chained``, ``engage``, and with ``engage=True`` also ``setpoint``, ``pgain`` and
        ``igain``.
        """
        token = self.require_token()
        missing = [k for k in self._SCAN_REQUIRED if k not in params]
        if missing:
            raise ValueError(
                f"{self.name}: start_scan missing required parameter(s): "
                f"{', '.join(missing)}"
            )
        allowed = set(self._SCAN_REQUIRED) | set(self._SCAN_OPTIONAL)
        unknown = sorted(set(params) - allowed)
        if unknown:
            raise ValueError(
                f"{self.name}: start_scan got unknown parameter(s): {', '.join(unknown)}"
            )
        return self._command_call("startScan", {"token": token, **params})

    _CONTINUOUS_OPTIONAL: tuple[str, ...] = (
        "config", "max_frames", "max_seconds", "interval_s", "withdraw_on_stop", "rail",
    )

    def set_continuous(self, enabled: bool, **opts: Any) -> dict[str, Any]:
        """Start or stop repeated imaging. Options: ``config``, ``max_frames``, ``max_seconds``,
        ``interval_s``, ``withdraw_on_stop``, ``rail`` (can only tighten the rail guard).
        Stopping is never refused for a dead bridge.
        """
        token = self.require_token()
        unknown = sorted(set(opts) - set(self._CONTINUOUS_OPTIONAL))
        if unknown:
            raise ValueError(
                f"{self.name}: set_continuous got unknown parameter(s): {', '.join(unknown)}"
            )
        return self._command_call(
            "setContinuous", {"token": token, "enabled": bool(enabled), **opts}
        )

    # -- write (puts voltage on a tip that is on the surface) -----------------

    def load_pattern(
        self, source: str | None = None, *, objects: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        """Compile a design for the next :meth:`start_write`. Nothing moves, and a refused load
        keeps the previous pattern.

        Give one of:

        - ``source``: a design name in the provider's ``data/designs``, a file path on the
          instrument PC, or an SVG/GDS/OASIS document as text. In SVG 1 unit is 1 nm; closed
          outlines are filled, open paths become wires.
        - ``objects``: a list of :func:`chiral_spec` / :func:`rect_spec` dicts.

        The reply lists the ``objects``. Their ``id`` is what :meth:`set_objects` and
        :meth:`start_write` take. Between ``strokes`` the tip lifts. A stroke over
        ``max_outwave_points`` is chained (``multi_segment_objects``): the tip stays down with
        the bias on, which has not been tried on the instrument yet. Check
        ``profile.curvature_clamped`` for the amplitude actually built, and
        ``speed_achieved_um_s`` for a write slower than requested.

        Refused: a design that cannot be compiled, spans over 2000 um, or has more than 2
        million points in one object or 4 million in all.
        """
        if (source is None) == (objects is None):
            raise ValueError(
                f"{self.name}: load_pattern takes exactly one of source= "
                f"(a design name, an instrument-PC path, or inline SVG/GDS/OASIS "
                f"text) or objects= (a list of inline object specs)"
            )
        token = self.require_token()
        if objects is not None:
            if isinstance(objects, (str, bytes, dict)) or not isinstance(objects, (list, tuple)):
                raise ValueError(
                    f"{self.name}: load_pattern objects= must be a list of object "
                    f"specs, got {type(objects).__name__}"
                )
            if not objects:
                raise ValueError(
                    f"{self.name}: load_pattern objects= is empty -- a pattern with "
                    f"no drawable geometry is a refusal on the provider too"
                )
            params: dict[str, Any] = {
                "token": token,
                "objects": [validate_object_spec(spec) for spec in objects],
            }
        else:
            params = {"token": token, "source": source}
        try:
            return self._command_call("loadPattern", params)
        except ZMQInstrumentError as e:
            data = e.data if isinstance(e.data, dict) else {}
            if e.code == INVALID_PARAMS and data.get("objects_over_cap") is not None:
                raise PatternTooLarge(str(e), code=e.code, data=e.data) from e
            raise

    def load_sample(self, file_name: str, *, fresh: bool = True) -> dict[str, Any]:
        """Load a sample scan file (e.g. ``SA40656B0000.ibw``) into the twin."""
        token = self.require_token()
        try:
            return self._command_call(
                "loadSample",
                {"token": token, "file": file_name, "fresh": bool(fresh)},
                timeout=10.0,
            )
        except ZMQInstrumentError as e:
            if "method not found" in str(e).lower():
                import json
                import urllib.request
                req = urllib.request.Request(
                    "http://localhost:7461/api/sample/load",
                    data=json.dumps(
                        {"file": file_name, "fresh": bool(fresh)}
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=10.0) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            raise

    def set_objects(self, updates: dict[str, dict[str, Any]]) -> dict[str, Any]:
        """Change properties of loaded objects without recompiling: ``{id: {field: value}}`` with
        ``voltage``, ``speed_um_s``, ``enabled``, ``chiral`` or ``fill``. Other fields keep
        their value. One bad id or field refuses the whole call, and so does a write in
        progress (:class:`Busy`). Returns the objects.
        """
        if not isinstance(updates, dict) or not updates:
            raise ValueError(
                f"{self.name}: set_objects updates= must be a non-empty dict of "
                f"id -> {{field: value}}, got {updates!r}"
            )
        for obj_id, fields in updates.items():
            if not isinstance(obj_id, str):
                raise ValueError(
                    f"{self.name}: set_objects updates= keys must be object ids "
                    f"(str), got {obj_id!r}"
                )
            if not isinstance(fields, dict):
                raise ValueError(
                    f"{self.name}: set_objects updates[{obj_id!r}] must be a dict "
                    f"of field -> value, got {type(fields).__name__}"
                )
        token = self.require_token()
        return self._command_call("setObjects", {"token": token, "updates": updates})

    def start_write(
        self,
        objects: str | list[int | str] = "all",
        *,
        setpoint: float | None = None,
        amp_gain: float | None = None,
        deadman_s: float | None = None,
    ) -> dict[str, Any]:
        """Start writing the loaded pattern and return ``{run_id, est_s, objects, segments,
        state, backend}``. :meth:`write` does this, waits and returns the result.

        ``objects`` is ``"all"`` (every enabled object) or a list of indices or ids, written
        even if they were before. ``setpoint`` is the tip-down deflection; ``amp_gain`` the
        gain of the external tip-bias amplifier (the DAC puts out ``V_tip / amp_gain``).
        ``deadman_s`` changes the dead-man time for the write; keep a heartbeat going anyway.
        ``est_s`` is an estimate. Refused with ``no_pattern`` if nothing is loaded.
        """
        token = self.require_token()
        params: dict[str, Any] = {"token": token, "objects": objects}
        if setpoint is not None:
            params["setpoint"] = float(setpoint)
        if amp_gain is not None:
            params["amp_gain"] = float(amp_gain)
        if deadman_s is not None:
            params["deadman_s"] = float(deadman_s)
        return self._command_call("startWrite", params)

    def abort_write(self) -> dict[str, Any]:
        """Stop a write and retract, no token needed. The partial result stays available from
        :meth:`get_write_result`, and :meth:`get_written` lists only what was completed.
        """
        params: dict[str, Any] = {"token": self._token} if self._token is not None else {}
        return self._command_call("abortWrite", params)

    # -- blocking helpers -----------------------------------------------------
    #
    # Start, poll on the read socket with a heartbeat running, and abort on any
    # error or Ctrl-C. The exception is a revoked token: someone may be driving
    # the instrument by then, so nothing is aborted and ControlRevoked is raised.

    def _poll_until_state_leaves(
        self,
        busy_state: str,
        *,
        poll: float,
        timeout: float,
        verb: str,
        heartbeat: Heartbeat | None = None,
    ) -> str:
        """Poll until the state is no longer ``busy_state``. Raises ``TimeoutError``, or
        :class:`ControlRevoked` if the heartbeat lost control.
        """
        deadline = time.monotonic() + timeout
        state = self.get_state()
        while state == busy_state:
            if (
                heartbeat is not None
                and heartbeat.died
                and isinstance(heartbeat.last_error, ControlRevoked)
            ):
                raise heartbeat.last_error
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"{self.name}: {verb} still {busy_state!r} after {timeout:g}s"
                )
            time.sleep(poll)
            state = self.get_state()
        return state

    @staticmethod
    def _as_control_revoked(
        exc: BaseException, heartbeat: Heartbeat | None
    ) -> ControlRevoked | None:
        """The :class:`ControlRevoked` behind ``exc``, raised directly or wrapped by
        :meth:`Heartbeat.__exit__`; None if it was something else.
        """
        if isinstance(exc, ControlRevoked):
            return exc
        if (
            heartbeat is not None
            and heartbeat.died
            and isinstance(heartbeat.last_error, ControlRevoked)
        ):
            return heartbeat.last_error
        return None

    def _run_polled(
        self,
        *,
        start_result: dict[str, Any],
        busy_state: str,
        poll: float,
        timeout: float,
        verb: str,
        on_abort: Callable[[], Any] | None = None,
        settle: Callable[[], dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        """Wait for a started run, with a heartbeat, and abort it if the wait fails.

        ``on_abort`` replaces the default :meth:`abort`. ``settle`` fetches the final record;
        it runs inside the heartbeat because it can take a while with the tip still down.
        """
        hb: Heartbeat | None = None
        cleanup = on_abort or (lambda: self.abort(scope=verb))
        try:
            with self.heartbeat_context() as hb:
                time.sleep(min(float(start_result.get("est_s") or 0.0), PRE_POLL_SLEEP_CAP))
                self._poll_until_state_leaves(
                    busy_state, poll=poll, timeout=timeout, verb=verb, heartbeat=hb
                )
                if settle is not None:
                    return settle()
        except BaseException as exc:
            revoked = self._as_control_revoked(exc, hb)
            if revoked is not None:
                raise revoked from None
            try:
                cleanup()
            except BaseException as abort_exc:  # noqa: BLE001 - never mask the ORIGINAL
                self.log.error(
                    "%s cleanup: abort() failed (%s) -- the original exception still "
                    "propagates", verb, abort_exc,
                )
            raise
        return None

    def _await_terminal_result(
        self, fetch: Callable[[], dict[str, Any]], *, run_id: str | None, verb: str,
    ) -> dict[str, Any]:
        """Fetch a run's record until it is ``completed`` or ``aborted``; right after the run it
        can briefly be neither. ``RuntimeError`` if it never settles.
        """
        deadline = time.monotonic() + SETTLE_CAP_S
        result = fetch()
        while not result.get("completed") and not result.get("aborted"):
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"{self.name}: {verb} {run_id!r} result never settled (neither "
                    f"completed nor aborted) within {SETTLE_CAP_S:g}s of leaving the "
                    f"busy state -- last record: completed={result.get('completed')!r}, "
                    f"aborted={result.get('aborted')!r}, error={result.get('error')!r}"
                )
            time.sleep(SETTLE_POLL_S)
            result = fetch()
        return result

    def approach(
        self, *, timeout: float = 60.0, poll: float = 0.5, **params: Any
    ) -> dict[str, Any]:
        """:meth:`start_approach`, wait, and return the final status, including the setpoint a
        relative engage resolved to. ``RuntimeError`` if it ends ``parked`` or in ``fault``.
        """
        self.require_token()
        result = self.start_approach(**params)
        run_id = result.get("run_id")
        self._run_polled(
            start_result=result, busy_state="approaching", poll=poll, timeout=timeout,
            verb="approach",
        )
        status = self.get_status()
        for key in APPROACH_RESOLUTION_KEYS:
            if key in result:
                status[key] = result[key]
        if status.get("state") in ("parked", "fault"):
            raise RuntimeError(
                f"{self.name}: approach {run_id!r} ended in {status['state']!r} "
                f"-- see get_status() for detail"
            )
        return status

    def scan(
        self, *, timeout: float = 1800.0, poll: float = 1.0, inline: bool = False, **params: Any
    ) -> dict[str, Any]:
        """:meth:`start_scan`, wait, and return :meth:`get_scan_result`. ``RuntimeError`` if the
        scan was aborted.
        """
        self.require_token()
        result = self.start_scan(**params)
        run_id = result.get("run_id")
        res = self._run_polled(
            start_result=result, busy_state="scanning", poll=poll, timeout=timeout, verb="scan",
            settle=lambda: self._await_terminal_result(
                lambda: self.get_scan_result(run_id, inline=inline), run_id=run_id, verb="scan",
            ),
        )
        if res.get("aborted"):
            raise RuntimeError(f"{self.name}: scan {run_id!r} was aborted")
        return res

    def write(
        self,
        objects: str | list[int | str] = "all",
        *,
        timeout: float = 1800.0,
        poll: float = 0.5,
        inline: bool = True,
        **params: Any,
    ) -> dict[str, Any]:
        """:meth:`start_write`, wait, and return :meth:`get_write_result` with the trace.
        ``RuntimeError`` if it was aborted or failed; :meth:`get_write_result` still has the
        partial trace. A timeout or Ctrl-C calls :meth:`abort_write`.
        """
        self.require_token()
        result = self.start_write(objects, **params)
        run_id = result.get("run_id")
        res = self._run_polled(
            start_result=result, busy_state="writing", poll=poll, timeout=timeout,
            verb="write", on_abort=self.abort_write,
            settle=lambda: self._await_terminal_result(
                lambda: self.get_write_result(run_id, inline=inline), run_id=run_id, verb="write",
            ),
        )
        if res.get("aborted") or res.get("error"):
            detail = "was aborted" if res.get("aborted") else f"ended with an error: {res['error']}"
            raise RuntimeError(
                f"{self.name}: write {run_id!r} {detail} -- get_write_result({run_id!r}, "
                f"inline=True) still has whatever partial trace the run produced"
            )
        return res

    @contextmanager
    def session(
        self,
        client: str,
        *,
        deadman_s: float = 30,
        withdraw_on_deadman: bool = False,
        **acquire_kwargs: Any,
    ):
        """Hold control for a block, and always withdraw and release at the end::

            with afm.session("overnight", deadman_s=60, withdraw_on_deadman=True):
                afm.approach(setpoint=1.0, pgain=0.0, igain=10.0)
                afm.scan(size_um=2, pixels=256, lines=256, line_rate_hz=20,
                         x_offset_um=0, y_offset_um=0)

        A write still running at the end is aborted first, since :meth:`withdraw` alone would
        not close its record. Cleanup errors are logged and never hide the block's own.
        """
        self.acquire_control(
            client, deadman_s=deadman_s, withdraw_on_deadman=withdraw_on_deadman,
            **acquire_kwargs,
        )
        try:
            yield self
        finally:
            try:
                if self.get_state() == "writing":
                    self.abort_write()
            except BaseException as e:  # noqa: BLE001 - cleanup must not throw
                self.log.error(
                    "session cleanup: checking for/aborting an in-flight write failed "
                    "(%s); proceeding to withdraw() anyway", e
                )
            try:
                self.withdraw()
            except BaseException as e:  # noqa: BLE001 - cleanup must not throw
                self.log.error(
                    "session cleanup: withdraw() failed (%s); falling back to safe_park", e
                )
                try:
                    self.safe_park("session cleanup failed")
                except BaseException as e2:  # noqa: BLE001 - cleanup must not throw
                    self.log.error("session cleanup: safe_park() also failed: %s", e2)
            try:
                self.release_control()
            except BaseException as e:  # noqa: BLE001 - never masks the body's exception
                self.log.error("session cleanup: release_control() failed: %s", e)


#: Timeout of a heartbeat, long because it may arrive while the service is busy.
HEARTBEAT_TIMEOUT_S = 5.0

#: Delay before retrying a failed beat.
HEARTBEAT_RETRY_S = 1.0

#: Keeps a beat that fails at once from becoming a busy loop.
MIN_RETRY_S = 0.1


class Heartbeat:
    """Refresh the dead-man from a background thread during a blocking call::

        with Heartbeat(afm, period=20):
            lockin.lockin_sweep(config, timeout=120)

    A failed beat is retried after ``retry_s`` until the block ends. :attr:`died` is set
    once nothing has succeeded for the dead-man time and clears if a later beat works.
    Losing control (:class:`ControlRevoked`) is final. If it is dead when the block ends,
    ``__exit__`` raises, unless the block is already raising something.

    Args:
        afm: the instrument to refresh.
        beat: what to call; default ``afm.heartbeat``, or ``afm.get_state`` without a token.
        period: seconds between beats.
        tolerate: failures in a row that count as dead when the dead-man time is unknown.
        beat_timeout_s: timeout of a default beat, at most half the period.
        retry_s: seconds before retrying a failed beat.
    """

    def __init__(
        self,
        afm: AFMLitho | None = None,
        beat: Callable[[], Any] | None = None,
        *,
        period: float = 10.0,
        tolerate: int = 3,
        beat_timeout_s: float = HEARTBEAT_TIMEOUT_S,
        retry_s: float = HEARTBEAT_RETRY_S,
    ):
        if tolerate < 1:
            raise ValueError("tolerate must be at least 1")
        if retry_s < MIN_RETRY_S:
            raise ValueError(
                f"retry_s must be at least {MIN_RETRY_S}s -- an instantly-failing beat "
                f"must not busy-loop"
            )
        if beat_timeout_s < MIN_TIMEOUT:
            raise ValueError(f"beat_timeout_s must be at least MIN_TIMEOUT ({MIN_TIMEOUT}s)")
        if beat is None:
            if afm is None:
                raise ValueError("Heartbeat needs an instrument or a beat callable")
            if getattr(afm, "token", None):
                # MIN_TIMEOUT also when a short dead-man makes period/2 smaller
                effective_timeout = max(MIN_TIMEOUT, min(beat_timeout_s, period / 2))
                beat = lambda: afm.heartbeat(timeout=effective_timeout)  # noqa: E731
            else:
                beat = afm.get_state
        self.afm = afm
        self.beat = beat
        self.period = period
        self.tolerate = tolerate
        self.beat_timeout_s = beat_timeout_s
        self.retry_s = retry_s
        #: None if unknown; then ``tolerate`` decides
        self.deadman_s: float | None = getattr(afm, "_deadman_s", None) if afm is not None else None
        self.log = getattr(afm, "log", None) or logging.getLogger("afm.heartbeat")
        #: beats that succeeded
        self.beats = 0
        #: failures in a row
        self.failures = 0
        #: all failures of this run
        self.failed_beats = 0
        self.last_error: BaseException | None = None
        self._died = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_success: float = 0.0

    @property
    def alive(self) -> bool:
        """Is the thread still beating?"""
        return self._thread is not None and self._thread.is_alive()

    @property
    def died(self) -> bool:
        """Has it given up (rather than been stopped)?"""
        return self._died.is_set()

    def _run(self) -> None:
        self._last_success = time.monotonic()
        while True:
            wait = self.retry_s if self.failures else self.period
            if self._stop.wait(wait):
                return
            try:
                self.beat()
            except BaseException as e:  # noqa: BLE001 - a beat thread never raises
                self.last_error = e
                if getattr(e, "code", None) == CONTROL_REVOKED:
                    # nothing left to refresh
                    self.log.error(
                        "heartbeat STOPPING: control was revoked (-32011) -- %s", e)
                    self._died.set()
                    return
                self.failures += 1
                self.failed_beats += 1
                elapsed = time.monotonic() - self._last_success
                self.log.warning(
                    "heartbeat beat failed (%d consecutive, %d total, %.1fs since last "
                    "success) -- retrying in %gs: %s",
                    self.failures, self.failed_beats, elapsed, self.retry_s, e)
                if not self._died.is_set():
                    if self.deadman_s is not None:
                        given_up = elapsed >= self.deadman_s
                    else:
                        given_up = self.failures >= self.tolerate
                    if given_up:
                        self.log.error(
                            "heartbeat: the token is surely gone (%s) -- nothing has "
                            "refreshed it in %.1fs; still retrying every %gs in case the "
                            "service recovers: %s",
                            (f"{elapsed:.1f}s >= deadman_s={self.deadman_s:.1f}s"
                             if self.deadman_s is not None
                             else f"{self.failures} consecutive failures >= tolerate="
                                  f"{self.tolerate}"),
                            elapsed, self.retry_s, e)
                        self._died.set()
                # keep trying: the service may recover
                continue
            if self._died.is_set():
                self._died.clear()
            self.failures = 0
            self.beats += 1
            self._last_success = time.monotonic()

    def start(self) -> Heartbeat:
        if self._thread is not None:
            raise RuntimeError("Heartbeat already started")
        self._stop.clear()
        self._died.clear()
        self._thread = threading.Thread(target=self._run, name="afm-heartbeat", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is None:
            return
        # long enough for a beat in progress to time out
        join_timeout = self.beat_timeout_s + self.retry_s + 1.0
        self._thread.join(timeout=join_timeout)
        if self._thread.is_alive():
            # keep the handle: the thread is still out there
            self.log.error(
                "heartbeat: the beat thread did not stop within %.1fs of being asked "
                "to -- a beat is still in flight past its own timeout budget; leaving "
                "the thread handle (see `alive`) instead of forgetting it", join_timeout)
            return
        self._thread = None

    def __enter__(self) -> Heartbeat:
        return self.start()

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.stop()
        if self._thread is not None:
            # the thread may still be changing the state read below
            if exc_type is None:
                raise RuntimeError(
                    "heartbeat: the beat thread did not stop -- a beat is still in "
                    "flight past its own timeout; heartbeat state is unreliable and "
                    "the instrument may or may not still be refreshed"
                )
            return
        if self._died.is_set() and exc_type is None:
            if getattr(self.last_error, "code", None) == CONTROL_REVOKED:
                raise RuntimeError(
                    "heartbeat lost control: the token was revoked (-32011 "
                    "control_revoked) -- a human took the instrument, or the "
                    "dead-man expired it; the instrument was not being refreshed "
                    "for part of this block"
                ) from self.last_error
            raise RuntimeError(
                f"heartbeat died: no beat succeeded for at least "
                f"{self.deadman_s if self.deadman_s is not None else self.tolerate}"
                f"{'s' if self.deadman_s is not None else ' consecutive failed beats'}; "
                f"the instrument was not being refreshed for part of this block"
            ) from self.last_error
        if self.failed_beats and not self._died.is_set():
            self.log.warning(
                "heartbeat: %d beat(s) failed during this block but the instrument "
                "recovered before it exited -- nothing to do", self.failed_beats)
