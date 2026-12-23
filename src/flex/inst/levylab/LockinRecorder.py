'''
Levylab FLEX instrument driver for Lockin Recorder.
<https://github.com/levylabpitt/lockin-recorder>

It records the Multichannel Lock-in and other instruments against time, and takes sweeps.

Authors:
Pubudu Wijesinghe <pubudu.wijesinghe@levylab.org>

Contact an author for any queries.
'''

from flex.inst.base import Instrument
import time
import os
from typing import Any, Optional, Union

_DEFAULT_ADDRESS = 'tcp://localhost:29530'

logpath = os.path.join(os.environ.get('LOCALAPPDATA'), 'Levylab', 'FLEX', 'logs')
os.makedirs(logpath, exist_ok=True)


class LockinRecorder(Instrument):
    def __init__(self, address=_DEFAULT_ADDRESS):
        super().__init__(address, log_file=os.path.join(logpath, "LockinRecorder.log"))

    # -------------- Experiment ---------------->

    def setExptFolder(self, folder: str) -> None:
        """Set the data folder. A relative one is inside Configure Experiment's device path."""
        self._send_command('setExptFolder', {'folder': folder})

    def getExptFolder(self) -> str:
        return self._send_command('getExptFolder')['result']['folder']

    def setExptComments(self, comments: str) -> None:
        """Set the comments stored with the next files."""
        self._send_command('setExptComments', {'comments': comments})

    def getExptComments(self) -> str:
        return self._send_command('getExptComments')['result']['comments']

    def setExptParam(self, param: str, value: Union[str, int, float, list]) -> None:
        """Record a value of the script, e.g. a stage position. A number becomes a column, which
        keeps the value until it is set again; text and lists are stored as a file property."""
        self._send_command('setExptParam', {param: value})

    def clearExptParam(self) -> None:
        """Forget the values of setExptParam."""
        self._send_command('clearExptParam')

    # -------------- Recording ---------------->

    def startRecording(self) -> None:
        """Start the lock-in vs time recording in the data folder."""
        self._send_command('startRecording', timeout=30)

    def stopRecording(self) -> None:
        self._send_command('stopRecording', timeout=30)

    def setInterval(self, seconds: float) -> None:
        """Set the time per saved row, also while recording."""
        self._send_command('setInterval', {'seconds': seconds})

    def getState(self) -> dict:
        """Everything at a glance: 'lockin', 'recording', 'path', 'rows', 'sweep', 'instruments'..."""
        return self._send_command('getState')['result']

    def getLatest(self) -> dict:
        """The last values of every lock-in channel and parameter, by column name."""
        return self._send_command('getLatest')['result']

    def configure(self, **settings: Any) -> dict:
        """Change any of folder, name, comments, interval, refresh, lockin and remote. Returns all settings."""
        return self._send_command('configure', settings)['result']

    # -------------- Sweeps ---------------->

    def startSweep(self, sweep_config: Optional[dict] = None) -> int:
        """Start a sweep, in the format of Lockin.setSweep, and return its number.
        Without a sweep_config: the sweep set in the window, like its 'Start sweep' button."""
        return self._send_command('startSweep', sweep_config or {})['result']

    def stopSweep(self) -> None:
        """Stop the running sweep. What was swept is saved; waitForSweep() returns its file."""
        self._send_command('stopSweep')

    def setSweepConfig(self, sweep_config: dict) -> None:
        """Set the sweep in the window, in the format of Lockin.setSweep, without starting it."""
        self._send_command('setSweepConfig', sweep_config)

    def getSweepConfig(self) -> dict:
        """The sweep set in the window, in the format of Lockin.setSweep."""
        return self._send_command('getSweepConfig')['result']

    def isSweeping(self) -> bool:
        return self.getState()['sweep']['running']

    def waitForSweep(self, timeout: Optional[float] = None) -> str:
        """Wait until the sweep is saved and return the path of its file."""
        end = None if timeout is None else time.monotonic() + timeout
        while (sweep := self.getState()['sweep'])['running']:
            if end is not None and time.monotonic() > end:
                raise TimeoutError(f"the sweep is not done after {timeout} s")
            time.sleep(0.5)
        if sweep['error']:
            raise RuntimeError(f"the sweep failed: {sweep['error']}")
        return sweep['path']

    def sweep(self, channel: Union[int, list, dict, None] = None, start: Optional[float] = None,
              end: Optional[float] = None, sweep_time: Optional[float] = None, wait: Optional[float] = None) -> str:
        """Sweep, wait for the end, and return the path of the file.

            sweep()                                      # as set in the window
            sweep(sweep_config)                          # in the format of Lockin.setSweep
            sweep(1, -0.1, 0.1, sweep_time=30)           # one output, in V and s
            sweep([{'Channel': 1, 'Start': -0.1, 'End': 0.1},
                   {'Channel': 2, 'Start': 0, 'End': 1, 'Pattern': 'Ramp /\\\\'}], sweep_time=30)

        wait is the time at the start values before the ramp, 1 s unless given. sweep_time and wait
        replace those of a sweep_config."""
        config = dict(channel) if isinstance(channel, dict) else {}
        if channel is not None and not config:
            if sweep_time is None:
                raise ValueError("give the sweep_time")
            config['sweepChannels'] = (channel if isinstance(channel, list)
                                       else [{'Channel': channel, 'Start': start, 'End': end}])
        if sweep_time is not None:
            config['sweepTime'] = sweep_time
        if wait is not None:
            config['initialWaitTime'] = wait
        self.startSweep(config)
        return self.waitForSweep()

    # -------------- Instruments and parameters ---------------->

    def getInstruments(self) -> list:
        """The connected instruments, whether each answers, and its last error."""
        return self._send_command('getInstruments')['result']

    def addInstrument(self, name: str, driver: str, address: str = '') -> None:
        """Connect the app to an instrument, e.g. addInstrument('PPMS', 'levylab.PPMS:PPMS').
        getDrivers() lists the drivers; an empty address is the driver's default."""
        self._send_command('addInstrument', {'name': name, 'driver': driver, 'address': address})

    def removeInstrument(self, name: str) -> None:
        self._send_command('removeInstrument', {'name': name})

    def getDrivers(self) -> dict:
        return self._send_command('getDrivers')['result']

    def readFunction(self, instrument: str, function: str, args: Union[list, dict, None] = None) -> dict:
        """Call a function of an instrument once. 'values' in the result has the fields to record."""
        return self._send_command('readFunction', {'instrument': instrument, 'function': function, 'args': args},
                                  timeout=30)['result']

    def getParameters(self) -> list:
        """The recorded parameters with their last values and errors."""
        return self._send_command('getParameters')['result']

    def addParameter(self, name: str, instrument: str, function: str, args: Union[list, dict, None] = None,
                     field: str = '', unit: str = '', every: float = 1) -> None:
        """Record a value of an instrument as a column, read every so many seconds:
        addParameter('Temperature', 'PPMS', 'getTemperature', [0], field='temperature', unit='K')"""
        self._send_command('addParameter', {'name': name, 'instrument': instrument, 'function': function,
                                            'args': args, 'field': field, 'unit': unit, 'every': every}, timeout=30)

    def removeParameter(self, name: str) -> None:
        self._send_command('removeParameter', {'name': name})

    # -------------- Window ---------------->

    def showUI(self) -> None:
        """Bring the window to the front, if it is open."""
        self._send_command('showUI')

    def hideUI(self) -> None:
        self._send_command('hideUI')


if __name__ == "__main__":
    recorder = LockinRecorder()
    print(recorder.help())
    print(recorder.getState())
    recorder.close()
