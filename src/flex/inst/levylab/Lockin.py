'''
Levylab FLEX instrument driver for Levylab Multichannel-lockin
<https://github.com/levylabpitt/Multichannel-Lockin>

Authors: 
Pubudu Wijesinghe <pubudu.wijesinghe@levylab.org>

Contact an author for any queries.
'''

from flex.inst.base import Instrument
from flex.inst.levylab.insttypes.DAQ import DAQ
from flex.inst.levylab.lockin_stream import STREAM_PORT, LockinStream
import time
import os
from typing import Literal

_DEFAULT_ADDRESS = 'tcp://localhost:29170'
_LABVIEW_CLASS_NAME = "Instrument.Lockin.lvclass"

logpath = os.path.join(os.environ.get('LOCALAPPDATA'), 'Levylab', 'FLEX', 'logs')
os.makedirs(logpath, exist_ok=True)

class Lockin(Instrument, DAQ):
    def __init__(self, address=_DEFAULT_ADDRESS):
        super().__init__(address, log_file=os.path.join(logpath, "Lockin.log"))
        # The same TC filters differently before and after 3.11, so keep the version
        try:
            self.metadata['idn'] = self.call('IDN', timeout=2)
        except Exception as e:
            self.logger.warning(f"Could not read the lock-in version: {e}")
    
    def setAO(self, ao_config:list):
        '''
        ao_config format:
        ao_config = [{'Enable?': False,
                    'Channel': 1,
                    'Amplitude': 0,
                    'Offset': 0,
                    'Frequency': 13,
                    'Phase': 0,
                    'Function': 'sine',
                    'Sweeping?': False,
                    'Limit AC': False,
                    'Limit DC?': False,
                    'Duty Cycle': False}]
        Add more channels to the list if needed
        '''
        cmd = 'setAO'
        param = ao_config
        self._send_command(cmd, param)

    def setAO_Amplitude(self, channel: int, value: float) -> None:
        cmd = 'setAO_Amplitude'
        param = {'Channel': channel, 'Amplitude': value}
        self._send_command(cmd, param)

    def setAO_DC(self, channel: int, value: float) -> None:
        cmd = 'setAO_DC'
        param = {'Channel': channel, 'DC': value}
        self._send_command(cmd, param)

    def setAO_Frequency(self, channel: int, value: float) -> None:
        cmd = 'setAO_Frequency'
        param = {'Channel': channel, 'Frequency': value}
        self._send_command(cmd, param)

    def setAO_Phase(self, channel: int, value: float) -> None:
        cmd = 'setAO_Phase'
        param = {'Channel': channel, 'Phase': value}
        self._send_command(cmd, param)

    def setAO_Function(self, channel: int, value: str) -> None:
        """
        Set the function of the specified analog output (AO) channel.
        Parameters:
        channel (int): The AO channel number to set the function for.
        value (str): The function to set for the AO channel. Must be one of {"Sine", "Triangle", "Square"}.
        Raises:
        ValueError: If the provided value is not one of the allowed values.
        """

        allowed_values = {"Sine", "Triangle", "Square"}
        if value not in allowed_values:
            raise ValueError(f"Invalid value: {value}. Allowed values are: {', '.join(allowed_values)}")
        
        cmd = 'setAO_Function'
        param = {'Channel': channel, 'Function': value}
        self._send_command(cmd, param)      

    def setREF(self, ref_config):
        '''
        ref_config format:
        ref_config = [{'Enable?': True,
                        'Channel': 1,
                        'Frequency': 13,
                        'Phase': 0,
                        'TC': 1e-3,
                        'Roll-Off': 2},
                        ]
        Add more channels to the list if needed
        '''
        cmd = 'setREF'
        param = ref_config
        self._send_command(cmd, param)

    def setREF_Frequency(self, channel: int, value: float) -> None:
        cmd = 'setREF_Frequency'
        param = {'Channel': channel, 'Frequency': value}
        self._send_command(cmd, param)

    def setREF_Phase(self, channel: int, value: float) -> None:
        cmd = 'setREF_Phase'
        param = {'Channel': channel, 'Phase': value}
        self._send_command(cmd, param)

    def setREF_TC(self, channel: int, value: float) -> None:
        """Set the time constant of a reference channel, in seconds.

        Before 3.11 the filter used twice the value set. From 3.11 it uses the value
        set: the same TC settles twice as fast, with about 1.4x the noise on X and Y.
        Double the TC to get the old filtering.
        """
        cmd = 'setREF_TC'
        param = {'Channel': channel, 'TC': value}
        self._send_command(cmd, param)

    def setREF_RollOff(self, channel: int, value: float) -> None:
        cmd = 'setREF_Roll-Off'
        param = {'Channel': channel, 'Roll-Off': value}
        self._send_command(cmd, param)

    def setDAQ(self):
        pass

    def setSampling(self, freq: int, samples: float) -> None:
        cmd = 'setSampling'
        param = {'Fs': freq, '#s': samples}
        self._send_command(cmd, param)

    def setFsOut(self, rate: float) -> float:
        """Set the output rate in Hz (3.11+); 0 is automatic, from the TC and roll-off.

        The lock-in applies Fs divided by a whole number, so the applied rate can
        differ from the request. Returns the applied rate.
        """
        self._send_command('setFsOut', {'FsOut': max(float(rate), 0.0)})
        return self.getFsOut()

    def getFsOut(self) -> float:
        """Output rate in use, in Hz (3.11+)."""
        result = self._send_command('getFsOut')['result']
        return result['FsOut'] if isinstance(result, dict) else result

    def getStreamInfo(self) -> dict:
        """Port, topics, subscriptions and running state of the live stream (3.11+)."""
        return self._send_command('getStreamInfo')['result']

    def setState(self, value: str) -> None:
        cmd = 'setState'
        param = {"State": value}
        self._send_command(cmd, param)

    def getState(self) -> str:
        cmd = 'getState'
        return self._send_command(cmd)['result']

    def getAO(self, channel):
        cmd = 'getAO'
        params = {'channel': channel}
        response = self._send_command(cmd, params)
        return response['result']
    
    def getAI(self, channel):
        cmd = 'getAI'
        params = {'channel': channel}
        response = self._send_command(cmd, params)
        return response['result']

    def getResults(self) -> dict:
        cmd = 'getResults'
        return self._send_command(cmd)['result']

    def getSampling(self):
        cmd = 'getSampling'
        return self._send_command(cmd)['result']

    def getAOconfig(self):
        cmd = 'getAOconfig'
        return self._send_command(cmd)['result']

    def getREFconfig(self):
        cmd = 'getREFconfig'
        return self._send_command(cmd)['result']

    def setInputGain(self, gains: list) -> None:
        """Set the input gain on every AI channel.

        `gains` is one value per channel, in channel order; the app's
        `setInputGain` takes the bare list as params (no channel key). To change
        one channel, read with getInputGain(), edit that index, write the list back.
        """
        self._send_command('setInputGain', list(gains))

    def setOutputGain(self, gains: list) -> None:
        """Set the output gain on every AO channel; one value per channel, in
        channel order, passed as a bare list (see setInputGain)."""
        self._send_command('setOutputGain', list(gains))

    def getInputGain(self) -> list:
        """Input gains on the AI channels, one value per channel, in channel order.

        The app's `getInputGain` takes no params and returns a bare list.
        """
        response = self._send_command('getInputGain')
        return response['result']

    def getOutputGain(self) -> list:
        """Output gains on the AO channels, one value per channel, in channel order."""
        response = self._send_command('getOutputGain')
        return response['result']

    def setSweep(self, sweep_config) -> None:
        '''
        sweep_config format:
        sweep_config = {'sweepTime': duration,
                'initialWaitTime': initial_wait,
                'returnToStart': False,
                'sweepChannels': [{'Enable?': True,
                                    'Channel': sweep_channel,
                                    'Start': start,
                                    'End': end,
                                    'Pattern': "pattern",
                                    'Table': [1]}
                                    # add more channels here if needed
                                    ]}
        '''
        self._send_command('setSweep', sweep_config)

    def setSweepTime(self, value: float) -> None:
        cmd = 'setSweepTime'
        param = {'SweepTime': value}
        self._send_command(cmd, param)
    
    def getSweepWaveforms(self) -> dict:
        cmd = 'getSweepWaveforms'
        return self._send_command(cmd)['result']

    def setInputOffset(self, offset_list: list) -> None:
        cmd = 'setInputOffset'
        param = offset_list
        self._send_command(cmd, param)

    def getInputOffset(self) -> list:
        cmd = 'getInputOffset'
        return self._send_command(cmd)['result']

    def setOutputOffset(self, offset_list: list) -> None:
        cmd = 'setOutputOffset'
        param = offset_list
        self._send_command(cmd, param)

    def getOutputOffset(self) -> list:
        cmd = 'getOutputOffset'
        return self._send_command(cmd)['result']

    def getInputDAQ(self) -> list:
        cmd = 'getInputDAQ'
        return self._send_command(cmd)['result']

    def getOutputDAQ(self) -> list:
        cmd = 'getOutputDAQ'
        return self._send_command(cmd)['result']

    def getLinkFrequency(self) -> dict:
        cmd = 'getLinkFrequency'
        return self._send_command(cmd)['result']

    def setLinkFrequency(self, freq:int, link:bool = True) -> None:
        cmd = 'setLinkFrequency'
        param = {'Link': link, 'Frequency': freq}
        self._send_command(cmd, param)

    def measureInputOffset(self,
                           zero: Literal['both', 'ac', 'dc', 'none'],
                           channels:list = [],
                           buffers: int = 0,
                           settle: int = 2,
                           timeout: int = 5) -> None:
        cmd = 'measureInputOffset'
        param = {'buffers': buffers,
                 'settle': settle,
                 'timeout': timeout,
                 'channels': channels,
                 'zero': zero
        }
        self._send_command(cmd, param)


# -------------- Custom functions ---------------->

    def stream(self, *topics: str, port: int = STREAM_PORT, timeout: float = 5) -> LockinStream:
        """Subscribe to the lock-in's live data (3.11+). Default topic: results.

        Topics: state, results, waveforms.ai, waveforms.ao, sweep.ai, sweep.ao,
        sweep.x, sweep.y; 'waveforms' or 'sweep' subscribes to the whole group.

            with lockin.stream('waveforms.ai') as live:
                for message in live:
                    t, v = message.times(), message.channel(1)
        """
        host = self._address.rsplit(':', 1)[0]
        return LockinStream(f"{host}:{port}", topics or ('results',), timeout=timeout)

    def get_lockin_result(self, channel: int, param: str, ref: int = 1) -> float:
        key = f"AI{channel}.{param}" if param == "Mean" else f"AI{channel}.Ref{ref}.{param}"
        response = self._send_command('getResults')
        results = response['result']['Results (Dictionary)']
        results_dict = {item['key']: item['value'] for item in results}
        return results_dict.get(key)

    def lockin_sweep(self, sweep_config: dict, timeout=10) -> None:        
        if self.getState() == 'sweeping':
            raise Exception('Request Denied! Already sweeping')    
        elif self.getState() == 'idle':
            self.setState('start')   
        self.setSweep(sweep_config)
        time.sleep(0.5)
        self.setState('start sweep')
        # wait for the sweep time since it'll anyway take that long (saves processor resources)
        wait_time = sweep_config.get("sweepTime") + sweep_config.get("initialWaitTime")
        time.sleep(wait_time) 
        start_time = time.time()
        while self.getState() == 'sweeping':
            if time.time() - start_time > timeout:
                raise TimeoutError(f"Sweep operation timed out after {timeout} seconds. Please check the Multichannel Lock-in Application.")
            time.sleep(0.5)

    def set_backgate(self, bg_channel:int, bg_target:float, sweep_rate:float, initial_wait:float = 1, tol:float = 1e-3):
        """
        Sweep the backgate voltage to a target value.

        Parameters
        ----------
        bg_channel : int
            Analog output channel used for the backgate.

        bg_target : float
            Target backgate voltage in volts (V).

        sweep_rate : float
            Sweep rate in seconds per volt (s/V).

        initial_wait : float, optional
            Delay before starting the sweep in seconds. Default is 1 s.

        tol : float, optional
            Voltage tolerance in volts used to determine whether
            the gate is already at the target voltage.
            Default is 1e-3 V.
        """
                
        current_bg = self.getAO(bg_channel)[bg_channel-1]['Y'][0]

        # Skip sweep if already at target
        if abs(bg_target - current_bg) < tol:
            print(f"Backgate already at {bg_target:.2f} V. Target is within tolerance.")
            return

        duration = abs(bg_target - current_bg) * sweep_rate

        print(f"Sweeping backgate from {current_bg:.2f} to {bg_target:.2f} V...")

        sweep_config = {'sweepTime': duration,
                'initialWaitTime': initial_wait,
                'returnToStart': False,
                'sweepChannels': [{'Enable?': True,
                                    'Channel': bg_channel,
                                    'Start': current_bg,
                                    'End': bg_target,
                                    'Pattern': "Ramp /",
                                    'Table': []}
                                    # add more channels here if needed
                                    ]}

        self.lockin_sweep(sweep_config)

    def set_ao(self, channel: int, **kwargs) -> None:
        """Update selected parameters of a single AO channel.
        allowed kwargs:
        'Enable?': True, 'Channel': 4, 'Amplitude': 0, 'Offset': 0,
        'Frequency': 13, 'Phase': 0, 'Function': 'sine', 'Sweeping?': False, 
        'Limit AC': False, 'Limit DC?': False, 'Duty Cycle': False}"""
        config = self.getAOconfig()
        ao = next((x for x in config if x['Channel'] == channel), None)
        if ao is None:
            raise ValueError(f"AO channel {channel} not found")
        ao.update(kwargs)
        self.setAO(config)

    def get_ao(self, channel: int) -> dict:
        """Return the configuration of a single AO channel."""
        config = self.getAOconfig()
        return next((x.copy() for x in config if x['Channel'] == channel), None)

if __name__ == "__main__":
    # Test the MCLockin class
    lockin = Lockin("tcp://localhost:29170",)
    lockin.set_amplitude(1, 0.01)
    lockin.set_freq(1, 13)
    lockin.set_func(1, 'Sine')
    print(lockin.get_lockin(channel=1, param='Theta', ref=1))
    lockin.close()
