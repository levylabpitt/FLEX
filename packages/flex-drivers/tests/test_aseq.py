"""ASEQSpectrometer tests with a fake libspectr (no real library, no hardware)."""

import numpy as np
import pytest

import flex_drivers.aseq.aseq as aseq_module
from flex_drivers.aseq import ASEQSpectrometer


def _v(x):
    """Unwrap a ctypes scalar (c_uint16(5) -> 5) for readable call assertions."""
    return x.value if hasattr(x, "value") else x


class FakeLib:
    """Stands in for the ctypes.CDLL handle.

    Its "functions" are plain closures assigned as instance attributes, because the
    driver sets ``.argtypes``/``.restype`` on each one, as on real ctypes function
    pointers (bound methods do not take arbitrary attributes).
    """

    def __init__(self):
        self.calls = []
        self.devices = 1
        self.connect_result = 0
        self.frame = np.zeros(3694)
        self.flash = b"SN-4242\n"
        self.frames_taken = 0
        self.params = (1, 0, 3, 1000)

        def getDeviceCount():
            return self.devices

        def connectToDeviceByIndex(index):
            self.calls.append(("connectToDeviceByIndex", _v(index)))
            return self.connect_result

        def disconnectDevice():
            self.calls.append(("disconnectDevice",))

        def setAcquisitionParameters(num_scans, num_blank, mode, exposure):
            self.params = (_v(num_scans), _v(num_blank), _v(mode), _v(exposure))
            self.calls.append(("setAcquisitionParameters", *self.params))
            return 0

        def getAcquisitionParameters(scans, blanks, mode, exposure):
            scans._obj.value, blanks._obj.value, mode._obj.value, exposure._obj.value = self.params
            return 0

        def setFrameFormat(start, end, reduction, num_pixels_ptr):
            self.calls.append(("setFrameFormat", _v(start), _v(end), _v(reduction)))
            return 0

        def getStatus(status_ptr, frames_ptr):
            frames_ptr._obj.value = 1
            return 0

        def getFrame(buffer, which):
            self.frames_taken += 1
            for i in range(len(buffer)):
                buffer[i] = int(self.frame[i])
            return 0

        def clearMemory():
            return 0

        def triggerAcquisition():
            return 0

        def readFlash(buffer, offset, size):
            chunk = self.flash[offset:offset + size]
            for i in range(size):
                buffer[i] = chunk[i] if i < len(chunk) else 0xFF
            return 0

        for fn in (getDeviceCount, connectToDeviceByIndex, disconnectDevice, setAcquisitionParameters,
                   getAcquisitionParameters, setFrameFormat, getStatus, getFrame, clearMemory,
                   triggerAcquisition, readFlash):
            setattr(self, fn.__name__, fn)


@pytest.fixture
def fake_lib(monkeypatch):
    lib = FakeLib()
    monkeypatch.setattr(aseq_module.ctypes, "CDLL", lambda path: lib)
    return lib


@pytest.fixture
def spec(fake_lib):
    return ASEQSpectrometer("spec", calibration_file="/nonexistent")  # forces the flash fallback


def _calibration_file(tmp_path, wavelengths):
    lines = ["SN-4242", "1.5"]  # serial, bck_aT
    lines += [str(w) for w in wavelengths]
    lines += ["2.0"] * 3653  # flat-field coefficients
    lines += ["4.0"] * 3653  # power coefficients
    path = tmp_path / "calib.clbr"
    path.write_text("\n".join(lines), encoding="utf-8")
    return str(path)


def test_connects_configures_and_reads_the_serial(fake_lib):
    spec = ASEQSpectrometer("spec", exposure_ms=2.5, num_scans=4, calibration_file="/nonexistent")
    assert fake_lib.calls[0] == ("connectToDeviceByIndex", 0)
    assert fake_lib.calls[1] == ("setAcquisitionParameters", 4, 0, 3, 250)  # 2.5 ms in 10 us units
    assert spec.serial == "SN-4242" and spec.idn()["serial"] == "SN-4242"
    assert spec.exposure_ms == pytest.approx(2.5) and spec.num_scans == 4


def test_no_device_or_a_failed_connect_raises(fake_lib):
    fake_lib.devices = 0
    with pytest.raises(ConnectionError, match="no ASEQ spectrometer"):
        ASEQSpectrometer("spec")
    fake_lib.devices = 1
    with pytest.raises(ConnectionError, match="index 3"):
        ASEQSpectrometer("spec", index=3)
    fake_lib.connect_result = 7
    with pytest.raises(RuntimeError, match="code 7"):
        ASEQSpectrometer("spec")


def test_exposure_is_set_in_milliseconds_as_property_and_parameter(spec, fake_lib):
    spec.exposure_ms = 20
    assert fake_lib.params == (1, 0, 3, 2000)
    spec.exposure(0.5)
    assert fake_lib.params[3] == 50 and spec.exposure() == pytest.approx(0.5)
    assert spec.get_acquisition_parameters()["exposure_time_10us"] == 50


def test_limits_refuse_bad_values_before_the_device(spec, fake_lib):
    fake_lib.calls.clear()
    for bad in (lambda: spec.exposure(0), lambda: spec.parameters["num_scans"](200),
                lambda: setattr(spec, "exposure_ms", 0.001), lambda: setattr(spec, "num_scans", 0)):
        with pytest.raises(ValueError):
            bad()
    assert fake_lib.calls == []


def test_a_settings_change_discards_one_stale_frame(spec, fake_lib):
    spec.get_raw_frame()
    assert fake_lib.frames_taken == 2  # the first after configuring is thrown away
    spec.get_raw_frame()
    assert fake_lib.frames_taken == 3
    spec.exposure_ms = 5
    spec.get_raw_frame()
    assert fake_lib.frames_taken == 5


def test_spectrum_subtracts_the_dark_level(spec, fake_lib):
    frame = np.full(3694, 100.0)
    frame[32:3685] = 150.0
    fake_lib.frame = frame
    wl, counts = spec.get_spectrum()
    assert len(wl) == len(counts) == 3653
    assert counts == pytest.approx(np.full(3653, 50.0))
    assert spec.spectrum() == pytest.approx(counts)
    assert spec.get_wavelength() is spec.wavelength


def test_capture_timeout(fake_lib, monkeypatch):
    def never_ready(status_ptr, frames_ptr):
        frames_ptr._obj.value = 0
        return 0

    fake_lib.getStatus = never_ready
    monkeypatch.setattr(aseq_module.time, "sleep", lambda s: None)
    spec = ASEQSpectrometer("spec", calibration_file="/nonexistent", capture_timeout=0.01)
    with pytest.raises(TimeoutError):
        spec.get_raw_frame()


def test_raw_frame_and_the_older_names(spec, fake_lib):
    fake_lib.frame = np.arange(3694, dtype=np.float64)
    for get in (spec.get_raw_frame, spec.get_raw_spectrum, spec.capture_frame):
        data = get()
        assert len(data) == 3694 and data[0] == 0 and data[-1] == 3693


def test_placeholder_axis_without_a_calibration(spec):
    wavelength, intensity = spec.get_calibrated_spectrum()
    assert len(wavelength) == len(intensity) == 3653
    assert wavelength[0] == pytest.approx(385.0)


def test_calibration_file_normalization_and_power(fake_lib, tmp_path):
    spec = ASEQSpectrometer("spec", calibration_file=_calibration_file(tmp_path, [500.0 + i for i in range(3653)]))
    frame = np.full(3694, 100.0)
    frame[32:3685] = 120.0
    fake_lib.frame = frame
    wavelength, normalized = spec.get_normalized_spectrum()
    assert wavelength[0] == pytest.approx(500.0)
    assert normalized == pytest.approx(np.full(3653, 10.0))  # 20 counts / flat-field 2
    _, calibrated = spec.get_calibrated_spectrum()
    assert calibrated == pytest.approx(np.full(3653, 10.0 * 4.0 / (1000 * 1.5)))


def test_a_red_to_blue_table_is_flipped_to_ascending(fake_lib, tmp_path):
    spec = ASEQSpectrometer("spec", calibration_file=_calibration_file(tmp_path, [4152.0 - i for i in range(3653)]))
    frame = np.zeros(3694)
    frame[32:3685] = np.arange(3653)
    fake_lib.frame = frame
    wl, counts = spec.get_spectrum()
    assert wl[0] < wl[-1]
    assert counts[0] == 3652 and counts[-1] == 0  # the pixels follow the axis


def test_calibration_is_read_from_flash(fake_lib):
    lines = ["SN-4242", "1.5"] + [str(400.0 + i) for i in range(3653)] + ["1"] * 3653 + ["1"] * 3653
    fake_lib.flash = ("\n".join(lines) + "\n").encode() + b"\xff\xff"
    spec = ASEQSpectrometer("spec")
    assert spec.read_calibration().startswith("SN-4242\n1.5\n400.0")
    assert spec.wavelength[0] == pytest.approx(400.0)


def test_operations_and_parameters_seen_by_a_station(spec):
    ops = spec.methods()
    for name in ("get_spectrum", "get_wavelength", "get_raw_frame", "capture_frame", "read_calibration"):
        assert ops[name]["read"] is True, name
    assert {"exposure", "num_scans", "spectrum"} <= set(spec.parameters)
    assert spec.parameters["exposure"].describe()["limits"] == {"min": 0.01, "max": 60_000}


def test_close_disconnects_once(spec, fake_lib):
    spec.close()
    spec.close()
    assert fake_lib.calls.count(("disconnectDevice",)) == 1


@pytest.mark.parametrize(
    ("plat", "arch", "expected"),
    [
        ("win32", "64bit", "libspectr64bit.dll"),
        ("win32", "32bit", "libspectr.dll"),
        ("darwin", "", "libspectr.dylib"),
        ("linux", "", "libspectr.so"),
    ],
)
def test_lib_filename_per_platform(plat, arch, expected):
    assert aseq_module._lib_filename(plat, arch) == expected
