# ruff: noqa: UP031  -- kept as Jenoptik's helper was written; it runs in a bare 32-bit Python
"""32-bit helper process wrapping Jenoptik's ``slms.dll`` (stdlib only).

``slms.dll`` is 32-bit only, so the 64-bit main process launches this script with a
32-bit Python (see :mod:`flex_drivers.jenoptik.slm`) and talks to it over stdin/stdout,
one JSON object per line:

    request : {"op": "<name>", "args": [...]}
    reply   : {"ok": true, "result": ...}  |  {"ok": false, "error": "..."}

Do not import numpy etc. here -- this runs in a bare 32-bit interpreter.
"""

import ctypes
import json
import os
import sys
import traceback
from ctypes import POINTER, byref, c_char_p, c_float, c_int, c_uint, c_uint16

LIB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib")
N_MAX_STRIPES = 640
DISPLAYS = {"A": 0, "B": 1}


class SLMError(RuntimeError):
    pass


class VersionInfo(ctypes.Structure):
    _fields_ = [("major", c_uint), ("minor", c_uint), ("year", c_uint), ("month", c_uint),
                ("day", c_uint), ("text", ctypes.c_char * 128)]


class ConfigData(ctypes.Structure):
    _fields_ = [("number_of_displays", c_uint), ("number_of_stripes", c_uint),
                ("max_number_of_patterns", c_uint), ("max_voltage", c_uint)]


def _load():
    os.add_dll_directory(LIB_DIR)  # so slms.dll finds libusb.dll
    lib = ctypes.WinDLL(os.path.join(LIB_DIR, "slms.dll"))  # __stdcall
    G = [c_uint, c_uint]  # guid_low, guid_high
    protos = {
        "SLM_Init": [],
        "SLM_Exit": [],
        "SLM_FindDevices": [c_uint, POINTER(c_uint), POINTER(c_uint)],
        "SLM_Connect": G,
        "SLM_Disconnect": G,
        "SLM_InitModulator": G,
        "SLM_ExitModulator": G,
        "SLM_GetVersion": G + [POINTER(VersionInfo)],
        "SLM_GetConfig": G + [POINTER(ConfigData)],
        "SLM_GetTemperature": G + [c_int, POINTER(c_float)],
        "SLM_Direct": G + [c_int, c_uint],
        "SLM_DirectStripe": G + [c_int, c_uint, c_uint],
        "SLM_DirectPattern": G + [c_int, c_uint, POINTER(c_uint)],
        "SLM_DirectEdgeStripes": G + [c_int, c_uint],
        "SLM_WritePattern": G + [c_int, c_uint, c_uint, POINTER(c_uint)],
        "SLM_ActivatePattern": G + [c_uint],
        "SLM_GetPattern": G + [c_int, c_uint, c_uint, POINTER(c_uint), POINTER(c_uint)],
        "SLM_SetHighVoltage": G + [c_int, c_int],
        "SLM_IsHighVoltageSet": G + [c_int, POINTER(c_int)],
        "SLM_GetLcdVoltage": G + [c_int, POINTER(c_float)],
        "SLM_GetADC": G + [POINTER(c_uint)],
        "SLM_SetDelay": G + [c_uint16],
    }
    for name, argtypes in protos.items():
        fn = getattr(lib, name)
        fn.argtypes = argtypes
        fn.restype = c_int
    lib.SLM_OperateTextCommand.argtypes = G + [c_char_p, POINTER(c_int)]
    lib.SLM_OperateTextCommand.restype = c_char_p
    return lib


class Server:
    def __init__(self):
        self.lib = _load()
        self.guid = None  # (low, high)
        self._check(self.lib.SLM_Init(), "SLM_Init")

    @staticmethod
    def _check(res, what):
        if res != 0:
            raise SLMError("%s failed (SLM_Result %d)" % (what, res))

    def _g(self):
        if self.guid is None:
            raise SLMError("not connected")
        return self.guid

    @staticmethod
    def _disp(d):
        return DISPLAYS[str(d).upper()]

    # -- ops (names are the wire protocol) ------------------------------------

    def op_find(self):
        buf = (c_uint * 256)()
        real = c_uint(0)
        self._check(self.lib.SLM_FindDevices(256, buf, byref(real)), "SLM_FindDevices")
        return ["%016X" % (buf[2 * i] | (buf[2 * i + 1] << 32)) for i in range(real.value // 2)]

    def op_connect(self, guid_hex):
        g = int(guid_hex, 16)
        guid = (g & 0xFFFFFFFF, g >> 32)
        self._check(self.lib.SLM_Connect(*guid), "SLM_Connect")
        self.guid = guid
        return "%016X" % g

    def op_disconnect(self):
        if self.guid is not None:
            self._check(self.lib.SLM_Disconnect(*self.guid), "SLM_Disconnect")
            self.guid = None

    def op_init(self):
        self._check(self.lib.SLM_InitModulator(*self._g()), "SLM_InitModulator")

    def op_exit_modulator(self):
        self._check(self.lib.SLM_ExitModulator(*self._g()), "SLM_ExitModulator")

    def op_version(self):
        v = VersionInfo()
        self._check(self.lib.SLM_GetVersion(*self._g(), byref(v)), "SLM_GetVersion")
        return {"major": v.major, "minor": v.minor, "date": "%04d-%02d-%02d" % (v.year, v.month, v.day),
                "text": v.text.decode("latin-1", "replace").strip()}

    def op_config(self):
        c = ConfigData()
        self._check(self.lib.SLM_GetConfig(*self._g(), byref(c)), "SLM_GetConfig")
        return {k: getattr(c, k) for k, _ in ConfigData._fields_}

    def op_temperature(self, sensor):
        t = c_float()
        self._check(self.lib.SLM_GetTemperature(*self._g(), self._disp(sensor), byref(t)), "SLM_GetTemperature")
        return t.value

    def op_direct(self, display, value):
        self._check(self.lib.SLM_Direct(*self._g(), self._disp(display), int(value)), "SLM_Direct")

    def op_direct_stripe(self, display, stripe, value):
        self._check(self.lib.SLM_DirectStripe(*self._g(), self._disp(display), int(stripe), int(value)),
                    "SLM_DirectStripe")

    def op_direct_pattern(self, display, values):
        arr = (c_uint * len(values))(*[int(v) for v in values])
        self._check(self.lib.SLM_DirectPattern(*self._g(), self._disp(display), len(values), arr),
                    "SLM_DirectPattern")

    def op_write_pattern(self, display, pattern, values):
        arr = (c_uint * len(values))(*[int(v) for v in values])
        self._check(self.lib.SLM_WritePattern(*self._g(), self._disp(display), int(pattern), len(values), arr),
                    "SLM_WritePattern")

    def op_activate_pattern(self, pattern):
        self._check(self.lib.SLM_ActivatePattern(*self._g(), int(pattern)), "SLM_ActivatePattern")

    def op_get_pattern(self, display, pattern):
        buf = (c_uint * N_MAX_STRIPES)()
        real = c_uint(0)
        self._check(self.lib.SLM_GetPattern(*self._g(), self._disp(display), int(pattern), N_MAX_STRIPES,
                                            buf, byref(real)), "SLM_GetPattern")
        return list(buf[:real.value])

    def op_set_high_voltage(self, display, high):
        self._check(self.lib.SLM_SetHighVoltage(*self._g(), self._disp(display), 1 if high else 0),
                    "SLM_SetHighVoltage")

    def op_is_high_voltage(self, display):
        v = c_int()
        self._check(self.lib.SLM_IsHighVoltageSet(*self._g(), self._disp(display), byref(v)),
                    "SLM_IsHighVoltageSet")
        return bool(v.value)

    def op_lcd_voltage(self, display):
        v = c_float()
        self._check(self.lib.SLM_GetLcdVoltage(*self._g(), self._disp(display), byref(v)), "SLM_GetLcdVoltage")
        return v.value

    def op_adc(self):
        v = c_uint()
        self._check(self.lib.SLM_GetADC(*self._g(), byref(v)), "SLM_GetADC")
        return v.value

    def op_text(self, command):
        err = c_int(0)
        reply = self.lib.SLM_OperateTextCommand(*self._g(), command.encode("ascii"), byref(err))
        text = (reply or b"").decode("latin-1", "replace")
        if err.value != 0:
            raise SLMError("text command %r failed (error %d): %s" % (command, err.value, text.strip()))
        return text

    def op_ping(self):
        return "pong"

    def shutdown(self):
        try:
            self.op_disconnect()
        finally:
            self.lib.SLM_Exit()


def main():
    out = sys.stdout
    try:
        srv = Server()
    except Exception as e:  # report load/init failure to the client, then quit
        out.write(json.dumps({"ok": False, "error": "startup: %s" % e}) + "\n")
        out.flush()
        return
    out.write(json.dumps({"ok": True, "result": "ready"}) + "\n")
    out.flush()
    try:
        for line in sys.stdin:
            if not line.strip():
                continue
            try:
                req = json.loads(line)
                if req["op"] == "quit":
                    out.write(json.dumps({"ok": True, "result": None}) + "\n")
                    out.flush()
                    break
                result = getattr(srv, "op_" + req["op"])(*req.get("args", []))
                reply = {"ok": True, "result": result}
            except Exception as e:
                reply = {"ok": False, "error": "%s: %s" % (type(e).__name__, e),
                         "trace": traceback.format_exc()}
            out.write(json.dumps(reply) + "\n")
            out.flush()
    finally:
        srv.shutdown()


if __name__ == "__main__":
    main()
