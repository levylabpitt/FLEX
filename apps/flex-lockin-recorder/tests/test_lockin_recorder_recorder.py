import json
import threading
import time

import numpy as np
import pytest
from nptdms import TdmsFile

from flex_lockin_recorder.recorder import LABVIEW_EPOCH, Recorder, SweepError
from flex_lockin_recorder.tdms import GROUP, DataFile

LOCKIN = ["AO1", "AO2", "AI1", "AI2", "X1", "X2", "Y1", "Y2"]


@pytest.fixture
def record(lockin, fake, tmp_path):
    def _record(**options):
        return Recorder(lockin, tmp_path / "log", name="SA1", stream_port=fake.port, **{"interval": 0.2, **options})
    return _record


def read(path):
    file = TdmsFile.read(path)
    assert [g.name for g in file.groups()] == [GROUP]
    return {c.name: c[:] for c in file[GROUP].channels()}, file.properties


def events(properties):
    return [v for k, v in properties.items() if k.startswith("Event.")]


def wait_until(condition, timeout=5):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


def test_time_log(record):
    rec = record(comments="cooldown")
    rec.set_value("Insertion", 78)
    rec.add_column("Temperature", lambda: 6.2)
    began = time.time()
    with rec:
        time.sleep(2)
    data, properties = read(rec.path)
    assert rec.path.name == "SA1.000000.tdms" and properties["name"] == "SA1.000000"
    assert list(data) == ["Insertion", "Time", "Temperature", *LOCKIN]
    assert {len(v) for v in data.values()} == {len(data["Time"])} and 8 <= len(data["Time"]) <= 11
    assert abs(data["Time"][0] - LABVIEW_EPOCH - began) < 0.5
    assert np.diff(data["Time"]).mean() == pytest.approx(0.2, abs=0.04)
    assert set(data["Temperature"]) == {6.2} and set(data["Insertion"]) == {78}
    assert "    cooldown\r" in properties["Notes"]
    assert "- AO 1: amp = 1.000 mV, DC = 100.000 mV, f = 13.00 Hz, phi = 0.00°, sine\r" in properties["Notes"]


def test_every_sample_is_averaged_once(record, fake):
    """X1 counts samples, so the row means weighted by the row sizes give the mean of all of them."""
    seen = []
    results = fake.results
    fake.results = lambda: seen.append(results()) or seen[-1]
    rec = record(scatter=True)
    with rec:
        time.sleep(1.5)
    data, _ = read(rec.path)
    n = np.sqrt(12 * data["X1_std"] ** 2 + 1)  # the std of n consecutive integers gives n
    first, last = data["X1"] - (n - 1) / 2, data["X1"] + (n - 1) / 2
    np.testing.assert_allclose(first[1:], last[:-1] + 1)


def test_sweep_while_recording(record):
    rec = record()
    with rec:
        rec.set_value("Insertion", 1)
        rec.add_column("Temperature", lambda: 4.0)
        sweep = rec.sweep(channel=1, start=-0.1, end=0.1, time=1, wait=0.2)
        time.sleep(0.5)
    data, properties = read(sweep.path)
    assert sweep.path.parent.name == "Sweeps"
    assert list(data) == ["Insertion", "Time", "Temperature", "Time-Array", *LOCKIN]
    assert data["AO1"][0] == -0.1 and data["AO1"][-1] == 0.1
    np.testing.assert_allclose(data["AI1"], 2 * data["AO1"])
    np.testing.assert_allclose(sweep["X1"], 3 * sweep["AO1"])
    assert np.diff(data["Time-Array"]).mean() == pytest.approx(0.0298, abs=1e-4)
    assert properties["Sweep-Data-Valid"] == "TRUE"
    assert json.loads(properties["<LockinSweep>"])["sweepChannels"][0]["Start"] == -0.1

    log, properties = read(rec.path)
    assert np.diff(log["Time"]).max() < 0.4
    assert any("sweep started: AO1 -0.1 to 0.1 V in 1 s" in e for e in events(properties))
    assert any(sweep.path.name in e for e in events(properties))


def test_sweep_starts_an_idle_lockin(record, fake):
    fake.state = "idle"
    with record() as rec:
        assert rec.sweep(1, 0, 0.1, 0.5, wait=0)["AO1"][-1] == 0.1


def test_sweep_data_missing_from_the_stream_is_read_from_the_lockin(record, fake):
    fake.skip_sweep_topics = True
    with record() as rec:
        sweep = rec.sweep(1, 0, 0.1, 0.5, wait=0)
    data, _ = read(sweep.path)
    np.testing.assert_allclose(data["Y1"], 4 * data["AO1"])


def test_an_earlier_sweep_is_not_taken_for_a_new_one(record, fake):
    with record() as rec:
        rec.sweep(1, 0, 0.1, 0.5, wait=0)
        time.sleep(1.5)
        fake.ignore_sweeps = True
        config = {"sweepTime": 0.5, "initialWaitTime": 0, "sweepChannels": []}
        with pytest.raises(SweepError, match="no data for this sweep"):
            rec.run_sweep(config, timeout=0.5)
    assert len(list(rec.sweep_folder.glob("*.tdms"))) == 1


def test_sweep_is_refused_while_the_lockin_sweeps(record, fake):
    with record() as rec:
        fake.config, fake.sweep_t0 = {"sweepTime": 60}, time.time()
        fake.state = "sweeping"
        with pytest.raises(SweepError, match="already sweeping"):
            rec.sweep(1, 0, 0.1, 0.5)


def test_gaps_are_noted(record, fake):
    with record() as rec:
        time.sleep(0.5)
        fake.silent = True
        time.sleep(1)
        fake.silent = False
        time.sleep(0.3)
        fake.seq["results"] += 3
        time.sleep(0.5)
    data, properties = read(rec.path)
    assert np.diff(data["Time"]).max() > 0.9
    text = " ".join(events(properties))
    assert "no data from the lock-in" in text and "data again after" in text
    assert "3 results messages were missed" in text


def test_a_column_that_fails_does_not_stop_the_log(record):
    broken = threading.Event()

    def temperature():
        if broken.is_set():
            raise TimeoutError("no answer")
        return 5.0

    with record() as rec:
        rec.add_column("Temperature", temperature, every=0.1)
        time.sleep(0.5)
        broken.set()
        time.sleep(0.5)
        rec._columns["Temperature"]._latest = (5.0, time.monotonic() - 100)
        time.sleep(0.5)
        broken.clear()
        time.sleep(0.5)
    data, properties = read(rec.path)
    assert np.isnan(data["Temperature"]).any() and data["Temperature"][-1] == 5.0
    text = " ".join(events(properties))
    assert "Temperature could not be read" in text and "Temperature is read again" in text


def test_column_must_be_a_number_with_a_free_name(record):
    rec = record()
    with pytest.raises(ValueError, match="expected a number"):
        rec.add_column("Status", lambda: {"status": "Stable", "finished": True})
    with pytest.raises(ValueError, match="choose one: a, b"):
        rec.add_column("Status", lambda: {"a": 1, "b": 2})
    for name in ("Time", "X1", "AO3"):
        with pytest.raises(ValueError, match="already used"):
            rec.set_value(name, 1)


def test_changed_channels_continue_in_a_new_file(record, fake):
    with record() as rec:
        time.sleep(0.8)
        fake.channels = [1]
        time.sleep(0.8)
    files = sorted(rec.folder.glob("*.tdms"))
    assert [f.name for f in files] == ["SA1.000000.tdms", "SA1.000001.tdms"]
    assert "X2" in read(files[0])[0] and "X2" not in read(files[1])[0]


def test_rows_wait_while_saving_fails(record, monkeypatch):
    append, failing = DataFile.append, threading.Event()

    def flaky(self, *args):
        if failing.is_set():
            raise PermissionError("in use")
        append(self, *args)

    monkeypatch.setattr(DataFile, "append", flaky)
    with record() as rec:
        time.sleep(0.8)
        failing.set()
        time.sleep(1)
        failing.clear()
        time.sleep(0.6)
    data, properties = read(rec.path)
    assert np.diff(data["Time"]).max() < 0.4
    assert "could not save" in " ".join(events(properties))


def test_log_is_readable_while_recording(record):
    with record() as rec:
        wait_until(lambda: rec.path and rec.path.exists() and rec.path.stat().st_size)
        assert len(read(rec.path)[0]["Time"]) >= 1


def test_script_and_column_share_an_instrument(record, lockin):
    """The column reads the same lock-in connection the script uses at full speed."""
    with record() as rec:
        rec.add_column("Rate", lockin.get_fs_out, every=0.01)
        for _ in range(200):
            assert lockin.get_state() == "started"
    data, properties = read(rec.path) if rec.path else ({}, {})
    assert not any("could not be read" in e for e in events(properties))


def test_a_block_cut_short_is_replaced(tmp_path):
    file = DataFile(tmp_path, "a.b", {"Notes": "n"})
    file.append({"Time": [1, 2]})
    with open(file.path, "ab") as f:
        f.write(b"TDSm partial")
    file.append({"Time": [3]})
    data, properties = read(file.path)
    assert data["Time"].tolist() == [1, 2, 3] and properties["Notes"] == "n"


def test_existing_files_are_kept(tmp_path):
    (tmp_path / "SA1.000007.tdms").write_bytes(b"old")
    file = DataFile(tmp_path, "SA1")
    file.append({"Time": [1]})
    assert file.path.name == "SA1.000008.tdms"
    assert (tmp_path / "SA1.000007.tdms").read_bytes() == b"old"


def test_a_number_is_found_in_the_ppms_reply(record):
    reply = {"temperature": 5, "status": "Stable", "finished": True, "rate": 2.0}
    rec = record()
    rec.add_column("Temperature", lambda: reply)
    rec.add_column("Ramp", lambda: reply, field="rate")
    with rec:
        time.sleep(0.6)
    data, _ = read(rec.path)
    assert set(data["Temperature"]) == {5} and set(data["Ramp"]) == {2}


def test_watching_and_recording_are_separate(record, tmp_path):
    rec = record()
    rec.folder, folder = None, rec.folder
    seen = []
    rec.on_row = seen.append
    with rec:
        wait_until(lambda: len(seen) > 2)
        assert not folder.exists()
        with pytest.raises(ValueError, match="choose a folder"):
            rec.sweep(1, 0, 0.1, 0.3, wait=0)
        assert rec.run_sweep({"sweepTime": 0.3, "initialWaitTime": 0, "sweepChannels": [
            {"Channel": 1, "Start": 0, "End": 0.1}]}, folder=tmp_path / "iv").path.exists()
        for number in range(2):
            rec.start_log(folder)
            time.sleep(0.7)
            rec.stop_log()
            data, properties = read(rec.path)
            assert rec.path.name == f"SA1.{number:06d}.tdms" and len(data["Time"]) == rec.rows_logged >= 3
            assert not events(properties)
        count = len(seen)
        wait_until(lambda: len(seen) > count + 1)


@pytest.mark.parametrize("forgets", [False, True])
def test_a_stopped_sweep_is_saved(record, fake, forgets):
    """Whether the lock-in sends the part that was swept or nothing."""
    fake.forget_stopped = forgets
    stop = threading.Event()
    with record() as rec:
        threading.Timer(2.5, stop.set).start()
        began = time.monotonic()
        sweep = rec.run_sweep({"sweepTime": 60, "initialWaitTime": 0.1, "returnToStart": False, "sweepChannels": [
            {"Enable?": True, "Channel": 1, "Start": 0, "End": 1, "Pattern": "Ramp /", "Table": []}]}, stop=stop)
        assert time.monotonic() - began < 12
    assert sweep.stopped and sweep.path.exists()
    data, properties = read(sweep.path)
    assert properties["Sweep-Stopped"] == "TRUE"
    assert 20 < len(data["AO1"]) == len(data["AI1"]) == len(data["Time-Array"]) < 150
    assert (np.diff(data["Time-Array"]) > 0).all()
    assert "sweep stopped" in " ".join(events(read(rec.path)[1]))


def test_text_and_true_false_are_recorded(record):
    reply = {"field": 0, "status": "Charging", "finished": False}
    with record() as rec:
        for name in reply:
            rec.add_column(name, lambda: reply, field=name, every=0.1)
        time.sleep(0.8)
        reply.update(field=1, status="Persistent µ", finished=True)
        time.sleep(0.8)
    data = TdmsFile.read(sorted(rec.folder.glob("*.tdms"))[-1])["Data.000000"]
    assert list(dict.fromkeys(data["status"][:])) == ["Charging", "Persistent µ"]
    assert (data["finished"][0], data["finished"][-1], data["field"][-1]) == (0, 1, 1)


def test_the_file_and_the_live_rows_have_their_own_rates(record):
    shown = []
    rec = record(interval=0.2, live_interval=1.0)
    rec.on_row = shown.append
    with rec:
        time.sleep(3)
        rec.interval = 0.5
        time.sleep(3)
    times = read(rec.path)[0]["Time"]
    steps = np.diff(times)
    assert np.median(steps[:8]) == pytest.approx(0.2, abs=0.08)
    assert np.median(steps[-4:-1]) == pytest.approx(0.5, abs=0.08)
    assert 4 <= len(shown) <= 7
