"""LevyLab Multichannel Lock-in driver.

<https://github.com/levylabpitt/Multichannel-Lockin>

Conforms to ``flex_drivers.levylab.capabilities.DAQ`` (``get_ai`` / ``set_ao``,
where ``set_ao`` drives the DC offset of the output channel).
"""

from __future__ import annotations

import time
from typing import Any, Literal

from flex.instrument import local
from flex.protocols import ZMQInstrument
from flex_drivers.levylab.lockin_stream import STREAM_PORT, LockinStream

_ALLOWED_AO_FUNCTIONS = {"Sine", "Triangle", "Square"}
_ZERO_MODES = ("both", "ac", "dc", "none")


class Lockin(ZMQInstrument):
    """Multichannel lock-in amplifier (LevyLab Instrument Framework app)."""

    lv_class = "Instrument.Lockin.lvclass"

    def __init__(self, name: str = "lockin", address: str = "tcp://localhost:29170", **kwargs):
        super().__init__(name, address, **kwargs)
        self.add_parameter("state", getter=self.get_state, doc="Lock-in state machine state")
        # Which lock-in took the data travels with it (the snapshot saves metadata): the
        # same time constant filters differently before and after 3.11.
        try:
            self.metadata["idn"] = self.call("IDN", timeout=2.0)
        except Exception as e:  # an old app without IDN still works
            self.log.debug("IDN unavailable: %s", e)

    def get_ao(self, channel: int) -> Any:
        """Read the analog output configuration of ``channel``."""
        return self.call("getAO", {"channel": channel})

    def get_ai(self, channel: int) -> Any:
        """Read the analog input of ``channel``."""
        return self.call("getAI", {"channel": channel})

    def get_ao_configs(self) -> list[dict]:
        """The configuration of every AO channel (IF ``getAOconfig``), one dict per channel."""
        return self.call("getAOconfig")

    def set_ao_configs(self, ao_config: list[dict]) -> None:
        """Write the configuration of several AO channels at once (IF ``setAO``).

        One dict per channel::

            [{"Enable?": False, "Channel": 1, "Amplitude": 0, "Offset": 0,
              "Frequency": 13, "Phase": 0, "Function": "sine", "Sweeping?": False,
              "Limit AC": False, "Limit DC?": False, "Duty Cycle": False}]
        """
        self.call("setAO", ao_config)

    def get_ao_config(self, channel: int) -> dict | None:
        """The configuration of one AO channel, or None if the app has no such channel."""
        return next((dict(c) for c in self.get_ao_configs() if c["Channel"] == channel), None)

    def update_ao_config(self, channel: int, **changes: Any) -> None:
        """Change selected fields of one AO channel, leaving the rest as they are.

        Keys are the app's own (``Amplitude``, ``Offset``, ``Frequency``, ``Phase``,
        ``Function``, ...); pass the ones with punctuation as ``**{"Enable?": True}``.
        """
        configs = self.get_ao_configs()
        ao = next((c for c in configs if c["Channel"] == channel), None)
        if ao is None:
            raise ValueError(f"AO channel {channel} not found")
        ao.update(changes)
        self.set_ao_configs(configs)

    def set_ao_amplitude(self, channel: int, value: float) -> None:
        self.call("setAO_Amplitude", {"Channel": channel, "Amplitude": value})

    def set_ao_dc(self, channel: int, value: float) -> None:
        self.call("setAO_DC", {"Channel": channel, "DC": value})

    def set_ao_frequency(self, channel: int, value: float) -> None:
        self.call("setAO_Frequency", {"Channel": channel, "Frequency": value})

    def set_ao_phase(self, channel: int, value: float) -> None:
        self.call("setAO_Phase", {"Channel": channel, "Phase": value})

    def set_ao_function(self, channel: int, value: str) -> None:
        """Set the AO waveform: Sine, Triangle, or Square."""
        if value not in _ALLOWED_AO_FUNCTIONS:
            raise ValueError(
                f"Invalid value: {value}. Allowed values are: {', '.join(_ALLOWED_AO_FUNCTIONS)}"
            )
        self.call("setAO_Function", {"Channel": channel, "Function": value})

    def get_ref_configs(self) -> list[dict]:
        """The configuration of every reference channel (IF ``getREFconfig``)."""
        return self.call("getREFconfig")

    def set_ref_configs(self, ref_config: list[dict]) -> None:
        """Write the configuration of several reference channels at once (IF ``setREF``).

        One dict per channel::

            [{"Enable?": True, "Channel": 1, "Frequency": 13, "Phase": 0,
              "TC": 1e-3, "Roll-Off": 2}]
        """
        self.call("setREF", ref_config)

    def set_ref_frequency(self, channel: int, value: float) -> None:
        self.call("setREF_Frequency", {"Channel": channel, "Frequency": value})

    def set_ref_phase(self, channel: int, value: float) -> None:
        self.call("setREF_Phase", {"Channel": channel, "Phase": value})

    def set_ref_tc(self, channel: int, value: float) -> None:
        """Set the time constant of reference ``channel``, in seconds (at most 10).

        Before 3.11 the filter used twice the value set. Since 3.11 it uses the value
        set, so the same setting settles twice as fast with about 1.4x the white noise
        on X and Y; double it for the old filtering. The lock-in's version is in this
        driver's ``metadata["idn"]``, which is saved with each experiment.
        """
        self.call("setREF_TC", {"Channel": channel, "TC": value})

    def set_ref_roll_off(self, channel: int, value: float) -> None:
        self.call("setREF_Roll-Off", {"Channel": channel, "Roll-Off": value})

    def get_input_gain(self) -> list:
        """Gains of the AI channels, one per channel in channel order."""
        return self.call("getInputGain")

    def set_input_gain(self, gains: list) -> None:
        """Set every AI gain at once; the app takes the bare list. To change one
        channel, edit that index of ``get_input_gain()`` and write the list back."""
        self.call("setInputGain", list(gains))

    def get_output_gain(self) -> list:
        """Gains of the AO channels, one per channel in channel order."""
        return self.call("getOutputGain")

    def set_output_gain(self, gains: list) -> None:
        """Set every AO gain at once (see ``set_input_gain``)."""
        self.call("setOutputGain", list(gains))

    def get_input_offset(self) -> list:
        """Offsets of the AI channels, one per channel in channel order."""
        return self.call("getInputOffset")

    def set_input_offset(self, offsets: list) -> None:
        """Set every AI offset at once; the app takes the bare list."""
        self.call("setInputOffset", list(offsets))

    def get_output_offset(self) -> list:
        """Offsets of the AO channels, one per channel in channel order."""
        return self.call("getOutputOffset")

    def set_output_offset(self, offsets: list) -> None:
        """Set every AO offset at once; the app takes the bare list."""
        self.call("setOutputOffset", list(offsets))

    def measure_input_offset(
        self,
        zero: Literal["both", "ac", "dc", "none"],
        channels: list[int] | None = None,
        buffers: int = 0,
        settle: int = 2,
        timeout: int = 5,
    ) -> None:
        """Have the app measure the AI offsets and zero them (IF ``measureInputOffset``).

        ``zero`` chooses what is zeroed; ``channels`` empty means every channel.
        ``settle`` and ``timeout`` are in seconds, as the app takes them.
        """
        if zero not in _ZERO_MODES:
            raise ValueError(f"zero must be one of {_ZERO_MODES}, got {zero!r}")
        self.call(
            "measureInputOffset",
            {
                "buffers": buffers,
                "settle": settle,
                "timeout": timeout,
                "channels": list(channels or []),
                "zero": zero,
            },
        )

    def get_input_daq(self) -> list:
        """The DAQ device and channel behind each AI channel (IF ``getInputDAQ``)."""
        return self.call("getInputDAQ")

    def get_output_daq(self) -> list:
        """The DAQ device and channel behind each AO channel (IF ``getOutputDAQ``)."""
        return self.call("getOutputDAQ")

    def get_link_frequency(self) -> dict:
        """Whether the AO and reference frequencies are linked, and the linked frequency."""
        return self.call("getLinkFrequency")

    def set_link_frequency(self, frequency: float, link: bool = True) -> None:
        """Link (or unlink) the AO and reference frequencies at ``frequency``."""
        self.call("setLinkFrequency", {"Link": link, "Frequency": frequency})

    def get_sampling(self) -> Any:
        """The sampling rate and number of samples (IF ``getSampling``). Since 3.11 it no
        longer includes the output rate: see :meth:`get_fs_out`."""
        return self.call("getSampling")

    def set_sampling(self, rate: int, samples: float) -> None:
        """Set the sampling rate in Hz and the number of samples per buffer.

        While acquiring, the lock-in (3.11+) stops, applies the new timing and starts
        again, and only if ``rate`` or ``samples`` changed. The output rate is not part
        of this (3.11+): a requested one is kept and recalculated; see :meth:`set_fs_out`.
        """
        self.call("setSampling", {"Fs": rate, "#s": samples})

    def get_fs_out(self) -> float:
        """The output rate the lock-in applies, in Hz (3.11+)."""
        result = self.call("getFsOut")
        return result.get("FsOut", result) if isinstance(result, dict) else result

    def set_fs_out(self, rate: float) -> float:
        """Request an output rate in Hz, without restarting the acquisition (3.11+).
        0 means automatic, from the reference time constant and roll-off.

        The lock-in applies Fs divided by a whole number, between Fs/#s and Fs, so the
        applied rate can differ from the request: it is returned, from :meth:`get_fs_out`.
        """
        self.call("setFsOut", {"FsOut": max(float(rate), 0.0)})
        return self.get_fs_out()

    def get_stream_info(self) -> dict:
        """The live data stream (3.11+): its port, topics, current subscriptions and
        whether it is running. Subscribe with :meth:`stream`."""
        return self.call("getStreamInfo")

    def get_stream_address(self, port: int | None = None) -> str:
        """Where the lock-in publishes its live data (3.11+): its host, port 29169.
        In a run script, open the stream with
        ``flex_drivers.levylab.lockin_stream.open_stream(station.lockin, "waveforms")``."""
        return f"{self._address.rsplit(':', 1)[0]}:{port or STREAM_PORT}"

    @local
    def stream(self, *topics: str, port: int | None = None, timeout: float = 5.0) -> LockinStream:
        """Subscribe to the lock-in's live data (3.11+), e.g. ``stream("waveforms.ai")``.

        Topics: ``state``, ``results``, ``waveforms.ai``, ``waveforms.ao``, ``sweep.ai``,
        ``sweep.ao``, ``sweep.x``, ``sweep.y``; ``waveforms`` or ``sweep`` is the group.
        Connects directly to the lock-in's PC (port 29169). Through a station, use
        ``open_stream(station.lockin, ...)`` instead. Close it when done (it is a
        context manager).
        """
        return LockinStream(self.get_stream_address(port), topics or ("results",), timeout=timeout)

    def get_results(self) -> dict:
        return self.call("getResults")

    def set_state(self, value: str) -> None:
        self.call("setState", {"State": value})

    def get_state(self) -> str:
        return self.call("getState")

    def set_sweep_time(self, value: float) -> None:
        """Set the sweep duration in seconds (IF ``setSweepTime``)."""
        self.call("setSweepTime", {"SweepTime": value})

    def get_sweep_waveforms(self) -> dict:
        return self.call("getSweepWaveforms")

    def set_sweep(self, sweep_config: dict) -> None:
        """Configure a sweep.

        sweep_config format::

            sweep_config = {"sweepTime": sweep_time,
                            "initialWaitTime": 2,
                            "returnToStart": False,
                            "sweepChannels": [{"Enable?": True,
                                               "Channel": channel,
                                               "Start": start,
                                               "End": stop,
                                               "Pattern": "Ramp /",
                                               "Table": []},
                                              ]}
        """
        self.call("setSweep", sweep_config)

    # -- capabilities.DAQ -----------------------------------------------------

    def set_ao(self, channel: int, value: float) -> None:
        """Canonical DAQ capability alias: set the DC value of an AO channel."""
        self.set_ao_dc(channel, value)

    # -- custom functions -----------------------------------------------------

    @staticmethod
    def _result_key(channel: int, param: str, ref: int) -> str:
        return f"AI{channel}.{param}" if param == "Mean" else f"AI{channel}.Ref{ref}.{param}"

    def get_lockin_result(self, channel: int, param: str, ref: int = 1) -> float | None:
        """Extract one value (e.g. ``X``, ``Theta``, ``Mean``) from ``getResults``."""
        return self.get_lockin_results(channel, (param,), ref)[param]

    def get_lockin_results(
        self, channel: int, params: tuple[str, ...] = ("X", "Y", "R", "Theta"), ref: int = 1
    ) -> dict[str, float | None]:
        """Several values from a single ``getResults`` call, so they share one acquisition."""
        results = self.get_results()["Results (Dictionary)"]
        by_key = {item["key"]: item["value"] for item in results}
        return {p: by_key.get(self._result_key(channel, p, ref)) for p in params}

    def lockin_sweep(self, sweep_config: dict, timeout: float = 10) -> None:
        """Run a sweep and block until it finishes."""
        state = self.get_state()
        if state == "sweeping":
            raise RuntimeError("Request Denied! Already sweeping")
        if state == "idle":
            self.set_state("start")
        self.set_sweep(sweep_config)
        time.sleep(0.5)
        self.set_state("start sweep")
        wait_time = sweep_config["sweepTime"] + sweep_config["initialWaitTime"]
        time.sleep(wait_time)
        start_time = time.time()
        while self.get_state() == "sweeping":
            if time.time() - start_time > timeout:
                raise TimeoutError(
                    f"Sweep operation timed out after {timeout} seconds. "
                    "Please check the Multichannel Lock-in Application."
                )
            time.sleep(0.5)

    def set_backgate(
        self,
        bg_channel: int,
        bg_target: float,
        sweep_rate: float,
        initial_wait: float = 1,
        tol: float = 1e-3,
    ) -> None:
        """Sweep the backgate voltage to a target value.

        Args:
            bg_channel: Analog output channel used for the backgate.
            bg_target: Target backgate voltage in volts (V).
            sweep_rate: Sweep rate in seconds per volt (s/V).
            initial_wait: Delay before starting the sweep in seconds. Default 1 s.
            tol: Voltage tolerance in volts used to determine whether the gate
                is already at the target voltage. Default 1e-3 V.
        """
        current_bg = self.get_ao(bg_channel)[bg_channel - 1]["Y"][0]

        # Skip sweep if already at target
        if abs(bg_target - current_bg) < tol:
            self.log.info("Backgate already at %.2f V. Target is within tolerance.", bg_target)
            return

        duration = abs(bg_target - current_bg) * sweep_rate
        self.log.info("Sweeping backgate from %.2f to %.2f V...", current_bg, bg_target)

        sweep_config = {
            "sweepTime": duration,
            "initialWaitTime": initial_wait,
            "returnToStart": False,
            "sweepChannels": [
                {
                    "Enable?": True,
                    "Channel": bg_channel,
                    "Start": current_bg,
                    "End": bg_target,
                    "Pattern": "Ramp /",
                    "Table": [],
                },
            ],
        }
        self.lockin_sweep(sweep_config)
