# ruff: noqa: B023  the lambdas are used within their turn of the loop
import json
import os
import signal
import socket
import subprocess
import sys
import time

import numpy as np
import pytest
from nptdms import TdmsFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import conftest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from flex_lockin_recorder.gui import app as app_module
from flex_lockin_recorder.gui.dialogs import AddInstrument, AddParameter, LargeText
from flex_lockin_recorder.service import Client


@pytest.fixture
def client(server):
    client = Client(server.port, client="script")
    yield client
    client.close()


@pytest.fixture
def window(server, tmp_path, monkeypatch):
    QApplication.instance() or QApplication([])
    warnings, windows, errors = [], [], []
    monkeypatch.setattr(sys, "excepthook", lambda *error: errors.append(error[1]))  # in the window's slots
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    settings = QSettings(str(tmp_path / "window.ini"), QSettings.Format.IniFormat)

    def _open():
        window = app_module.Window(server.port, settings)
        window.warnings = warnings
        windows.append(window)
        until(lambda: window.rows.count > 1)
        return window

    yield _open
    for window in windows:
        window.recording = window.sweeping = window.up = False
        window.close()
    assert not errors


def until(condition, timeout=20):
    def met():
        QApplication.processEvents()
        return condition()

    conftest.until(met, timeout)


def test_a_sweep_needs_no_recording(window):
    w = window()
    assert w.sweep.isEnabled() and w.record.isEnabled()
    assert "AO1 jumps from 100 mV to 0 V" in w.jump.text()
    w.from_present.click()
    until(lambda: not w.jump.text())
    w.ramps.rows[0][1].setValue(0)
    w.ramps.rows[0][2].setValue(0.1)
    w.time.setValue(1.5)
    w.wait.setValue(0.2)
    w.sweep.click()
    until(lambda: w.sweeping and w.sweep_plot.data)  # live points
    assert w.sweep.text() == "Stop sweep"
    until(lambda: w.sweep_plot.note.text().startswith("Saved"))
    x, y = w.sweep_plot.curve.getData()
    np.testing.assert_allclose(y, 2 * x)
    assert x[0] == 0 and x[-1] == 0.1
    until(lambda: w.sweep.isEnabled())
    assert not w.recording and not w.warnings

    w.sweep_plot.keep.setChecked(True)
    w.sweep.click()
    until(lambda: w.sweeping)
    until(lambda: w.sweep_plot.note.text().startswith("Saved"))
    assert len(w.sweep_plot.old[-1].getData()[0]) == len(x)


def test_a_sweep_of_two_outputs_with_patterns(window, fake):
    w = window()
    w.ramps.add()
    up_down, table = w.ramps.rows
    up_down.end.setValue(0.1)
    up_down.pattern.setCurrentText("/\\")
    table.pattern.setCurrentText("Table")
    assert not table.start.isEnabled() and up_down.start.isEnabled()
    table.table.setText("0, x")
    w.sweep.click()
    assert "separated by commas" in w.warnings.pop()
    table.table.setText("0.2, 0.3, 0.1")
    w.time.setValue(1)
    w.wait.setValue(0.1)
    w.sweep.click()
    until(lambda: w.sweep_plot.note.text().startswith("Saved"))
    assert [(c["Pattern"], c["Table"], c["Start"], c["End"]) for c in fake.config["sweepChannels"]] == [
        ("Ramp /\\", [], 0, 0.1), ("Table", [0.2, 0.3, 0.1], 0.2, 0.1)]

    plot = w.sweep_plot
    assert plot.x.names[:2] == ["AO1", "AO2"]
    for name in ("AO2", "X1"):
        plot.x.choose(name)
        np.testing.assert_array_equal(plot.curve.getData()[0], plot.data[name])
    assert not w.warnings


def test_recording_with_a_parameter_from_another_instrument(window, fake):
    w = window()
    add = AddInstrument(w.connections)
    until(lambda: add.driver.count())
    add.driver.setCurrentIndex(add.driver.findData("any app"))
    add.address.setText(fake.address)
    add.name.setText("PPMS")
    add._add()
    until(lambda: any(i["ok"] for i in w.status["state"]["instruments"]))
    until(lambda: w.instrument_chips)
    assert w.instrument_chips[0].text() == "PPMS"

    add = AddParameter(w.connections, w.status["state"]["instruments"])
    until(lambda: add.functions)
    add.function.setCurrentText("getTemperature")
    assert not add.add.isEnabled()
    add.read.click()
    until(lambda: add.add.isEnabled())
    assert add._chosen() == [{"name": "Temperature", "field": "temperature", "unit": "K"},
                             {"name": "Temperature status", "field": "status", "unit": ""},
                             {"name": "Temperature finished", "field": "finished", "unit": ""}]
    add._add()
    until(lambda: w.rows.last("Temperature") == 4.2)
    assert [w.parameters.item(i, 1).text() for i in range(3)] == ["4.2 K", "Stable", "1"]
    assert "Temperature status" not in w.rows.names()

    w.record.click()
    until(lambda: w.recording and w.status["state"]["rows"] > 3)
    assert w.record.text() == "Stop recording"
    shown = w.time_plot.curves[0][0].getData()
    assert len(shown[0]) > 5 and abs(shown[0][-1] - time.time()) < 3
    w.record.click()
    until(lambda: not w.recording)
    assert not w.warnings


def test_a_click_on_the_arrows_changes_the_rate(window, client):
    w = window()
    w.interval.stepUp()
    until(lambda: client.call("get_state") and w.status["settings"]["interval"] == 1.2)
    box = w.time_plot.refresh_every
    box.choose("0.2 s")
    until(lambda: w.status["settings"]["refresh"] == 0.2)
    seen = w.rows.count
    time.sleep(1.5)
    until(lambda: w.rows.count >= seen + 5, timeout=1)
    client.call("configure", refresh=3, interval=2)
    until(lambda: box.currentText() == "3 s" and w.interval.value() == 2)


def test_the_window_keeps_an_interval_it_cannot_show_and_follows_a_run(window, client):
    w = window()
    client.call("configure", interval=0.125)
    until(lambda: w.interval.value() == pytest.approx(0.125, abs=0.006))
    client._request("leaseAcquire", 5, holder="run 7", token="t", ttl=30)
    until(lambda: w.held)
    client._link.call("call", {"instrument": "recorder", "method": "start_recording", "lease": "t"})
    until(lambda: w.recording and w.time_plot.regions[0].isVisible())

    def shaded():
        first, last = w.time_plot.regions[0].getRegion()
        return last - first

    seen = w.rows.count
    until(lambda: w.rows.count > seen + 3 and shaded() > 1)
    client._request("leaseRelease", 5, token="t")
    until(lambda: w.record.isEnabled())
    w.record.click()
    until(lambda: not w.recording)
    w.record.click()
    until(lambda: w.recording)
    assert client.call("get_settings")["interval"] == 0.125 and not w.warnings


def test_dark_mode_is_remembered(window):
    w = window()
    dark = w.dark
    w.theme_button.click()
    assert w.dark is not dark and w.theme_button.toolTip() == ("Dark mode" if dark else "Light mode")
    assert window().dark is not dark


def test_plots_follow_the_choices(window):
    w = window()
    w.time_plot.show_column("AI2")
    assert np.nanmax(w.time_plot.curves[0][0].getData()[1]) == pytest.approx(0.2)
    w.show()
    w.time_plot.x[0].choose("X1")
    x, _ = w.time_plot.curves[0][0].getData()
    assert x[-1] == w.rows.last("X1")
    until(lambda: w.time_plot.plots[0].vb.viewRange()[0][1] < 1e6)  # not the range of the time
    assert w.time_plot.x[1].currentText() == "Time" and w.time_plot.plots[1].vb.linkedView(0) is None


def test_several_curves_in_a_plot(window, client):
    client.call("configure", wiring={"current": 1, "plus": 2, "excitation": 1})
    w = window()
    until(lambda: "R 4T" in w.rows.names())
    plot, (top, bottom) = w.time_plot, w.time_plot.y

    def tick(curves, name, on=True):
        curves.findItems(name, Qt.MatchFlag.MatchExactly)[0].setCheckState(
            Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

    def drawn(place):
        return [len(c.getData()[0]) > 0 if c.getData()[0] is not None else False for c in plot.curves[place]]

    plot.presets["Resistance and conductance"].click()
    assert top.shown == ["R 2T", "R 4T"] and bottom.shown == ["G 2T", "G 4T"]
    assert drawn(0) == drawn(1) == [True, True, False, False]
    tick(top, "R 2T", on=False)
    assert drawn(0) == [False, True, False, False]  # R 4T keeps its colour
    tick(top, "R 4T", on=False)
    assert top.shown == ["R 4T"]  # never empty
    tick(top, "X1")  # another unit starts over
    for name in ("X2", "Y1"):
        tick(top, name)
    plot.show_column("Y2", add=True)
    assert top.shown == ["X1", "X2", "Y1", "Y2"] and drawn(0) == [True] * 4
    item = top.findItems("AI1", Qt.MatchFlag.MatchExactly)[0]
    assert not item.flags() & Qt.ItemFlag.ItemIsEnabled
    plot.plots[0].titleLabel.item.linkActivated.emit("X2")
    assert drawn(0) == [True, False, True, True] and "hidden" in plot.plots[0].titleLabel.text
    plot.presets["Lock-in signals"].click()
    assert top.shown == ["X1"] and bottom.shown == ["X2"]
    plot.log[1].setChecked(True)
    y = plot.curves[1][0].getData()[1]
    assert np.nanmax(y) == pytest.approx(np.log10(np.nanmax(w.rows.get("X2"))), abs=0.2)


def test_channels_are_in_submenus(window):
    w = window()
    x = w.time_plot.x[0]
    entries = {a.text(): a.menu() for a in x.menu().actions()}
    assert list(entries) == ["Time", "X", "Y", "AI", "AO"] and entries["Time"] is None
    assert [a.text() for a in entries["AO"].actions()] == ["AO1", "AO2", "AO1 AC", "AO2 AC"]
    entries["X"].actions()[1].trigger()
    assert x.currentText() == x.text() == "X2" == w.time_plot.plots[0].getAxis("bottom").labelText


def test_a_constant_has_a_readable_axis(window):
    w = window()
    w.show()
    plot = w.time_plot
    plot.show_column("AI1")  # always 0.2 V

    def height():
        low, high = plot.plots[0].vb.viewRange()[1]
        return high - low

    until(lambda: 0.01 < height() < 0.1)
    plot.show_column("X1")
    until(lambda: height() > 1)


def test_comments_in_a_larger_box(window, client):
    w = window()
    w.comments.setPlainText("one")
    w._enlarge_comments()
    dialog = w.findChild(LargeText)
    dialog.text.appendPlainText("two")
    dialog.accept()
    assert w.comments.toPlainText() == "one\ntwo"
    until(lambda: client.call("get_settings")["comments"] == "one\ntwo")


def test_paused_plots_hold_still_while_recording_goes_on(window):
    w = window()
    w.time_plot.pause.click()
    w.record.click()
    until(lambda: w.recording and w.status["state"]["rows"] > 3)
    assert not w.time_plot.regions[0].isVisible()  # it began after what is shown
    w.time_plot.pause.click()
    until(lambda: w.time_plot.regions[0].isVisible())
    w.time_plot.pause.click()
    x, _ = w.time_plot.curves[0][0].getData()
    seen, saved = w.rows.count, w.status["state"]["rows"]
    until(lambda: w.rows.count > seen + 3 and w.status["state"]["rows"] > saved + 1)
    np.testing.assert_array_equal(w.time_plot.curves[0][0].getData()[0], x)
    assert w.time_plot.regions[0].getRegion()[1] <= x[-1]
    w.time_plot.show_column("AI2")  # another column, up to the same time
    np.testing.assert_array_equal(w.time_plot.curves[0][0].getData()[0], x)
    w.time_plot.pause.click()
    assert w.time_plot.curves[0][0].getData()[0][-1] > x[-1] and w.time_plot.pause.text() == "Pause"
    w.record.click()
    until(lambda: not w.recording)


def test_plots_can_be_copied(window):
    w = window()
    w.show()
    clipboard = QApplication.clipboard()
    dark = w.dark
    for button in (*w.time_plot.copy, w.sweep_plot.copy):
        clipboard.clear()
        button.click()
        image = clipboard.image()
        assert image.width() > 800 and image.pixelColor(1, 1).name() == "#ffffff"
    assert w.time_plot.theme is w.sweep_plot.theme is (app_module.DARK if dark else app_module.LIGHT)


def test_conductance_from_the_wiring(window, client):
    client.call("configure", wiring={"current": 1, "plus": 2, "excitation": 1})
    w = window()
    until(lambda: "R 4T" in w.rows.names())
    w.time_plot.y[0].choose("G 2T")
    w.time_plot.x[0].choose("X1")
    x, y = w.time_plot.curves[0][0].getData()
    np.testing.assert_allclose(y, x / 0.001)
    assert w.levels.item(0, 2).text() == "1 mV" and w.levels.horizontalHeaderItem(2).text() == "AO AC"

    first, second = (dialog.wiring for dialog in w.plot_settings)
    box = first.boxes["excitation"]
    box.setCurrentText("Auto")
    box.activated.emit(box.currentIndex())
    until(lambda: second.boxes["excitation"].currentText() == "Auto")
    assert not second.hint.isHidden()  # both are at 13 Hz
    box = second.boxes["minus"]
    box.setCurrentText("AI2")
    box.activated.emit(box.currentIndex())
    until(lambda: w.warnings and box.currentData() is None)
    assert "must be different" in w.warnings.pop()

    w.sweep_plot.x.choose("V 4T")
    w.sweep_plot.y.choose("I")
    client.call("start_sweep", config={"sweepTime": 1, "initialWaitTime": 0.1,
                                       "sweepChannels": [{"Channel": 1, "Start": 0, "End": 0.1}]})
    until(lambda: w.sweep_plot.note.text().startswith("Saved"))
    x, y = w.sweep_plot.curve.getData()
    np.testing.assert_allclose(y, w.sweep_plot.data["AI1"])
    path = client.call("get_state")["sweep"]["path"]
    assert json.loads(TdmsFile.read(path).properties["<Wiring>"]) == {
        "current": 1, "plus": 2, "minus": None, "excitation": None, "reference": 1}
    w.up = False  # closing it now leaves the service
    w.close()
    again = window()
    until(lambda: again.time_plot.y[0].shown == ["G 2T"] and again.time_plot.x[0].currentText() == "X1")


def test_a_refusal_is_shown_and_nothing_starts(window):
    w = window()
    w.folder.setText("relative")
    w.record.click()
    until(lambda: w.warnings)
    assert "full path" in w.warnings[0]
    until(lambda: w.record.isEnabled())
    assert not w.recording


def test_scripts_and_window_share_the_settings(window, client, tmp_path):
    w = window()
    client.call("configure", folder=str(tmp_path / "script"), comments="from a script")
    until(lambda: w.folder.text() == str(tmp_path / "script") and w.comments.toPlainText() == "from a script")
    client.call("start_recording")
    until(lambda: w.recording)


def test_leaving_a_field_does_not_undo_what_a_script_set(window, client, tmp_path):
    w = window()
    w.show()
    w.activateWindow()
    for field, name in ((w.folder, "folder"), (w.name, "name"), (w.comments, "comments")):
        value = str(tmp_path / "script")
        field.setFocus()
        until(field.hasFocus)
        client.call("configure", **{name: value})
        until(lambda: (field.toPlainText() if name == "comments" else field.text()) == value)
        w.lockin_chip.setFocus()
        seen = w.status
        until(lambda: w.status is not seen)
        time.sleep(0.3)
        assert client.call("get_state") and client.call("get_settings")[name] == value

    w.name.setFocus()
    w.name.selectAll()
    QTest.keyClicks(w.name, "typed")
    client.call("configure", name="script")
    time.sleep(0.5)
    w.lockin_chip.setFocus()
    until(lambda: client.call("get_settings")["name"] == "typed")


def test_the_sweep_is_shared_with_scripts(window, client, fake):
    w = window()
    ramps = [{"Channel": 3, "Start": 0.1, "End": 0.2}, {"Channel": 4, "Start": 0, "End": 0, "Pattern": "Table",
                                                       "Table": [0, 0.5, 0.25]}]
    client.call("set_sweep_config", config={"sweepTime": 5, "sweepChannels": ramps})
    until(lambda: len(w.ramps.rows) == 2 and w.time.value() == 5)
    assert w.ramps.rows[0].channel.value() == 3 and w.ramps.rows[1].table.text() == "0, 0.5, 0.25"
    until(lambda: w.call_label.text().startswith("Controlled by script: set_sweep_config"))

    w.ramps.rows[0].end.setValue(0.3)
    until(lambda: client.call("get_sweep_config")["sweepChannels"][0]["End"] == 0.3)
    w.time.setValue(60)
    w.sweep.click()
    until(lambda: w.sweeping and w.sweep.isEnabled() and w.sweep_plot.data)
    assert w.sweep.text() == "Stop sweep"
    w.sweep.click()
    until(lambda: w.sweep_plot.note.text().startswith("Stopped early, saved"))
    until(lambda: w.sweep.text() == "Start sweep" and w.sweep.isEnabled())
    assert fake.config["sweepTime"] == 60 and not w.warnings


def test_recording_goes_on_without_the_window(window, monkeypatch):
    first = window()
    first.record.click()
    until(lambda: first.recording and first.rows.count > 3)
    monkeypatch.setattr(QMessageBox, "exec", lambda box: None)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: box.defaultButton())
    first.close()
    seen = first.rows.count
    time.sleep(1.5)
    second = window()
    until(lambda: second.recording and second.rows.count > seen + 5)
    assert np.diff(second.rows.get("Time")).max() < 0.8


def test_a_run_locks_the_window(window, server):
    w = window()
    w.show()
    link = Client(server.port, client="FLEX station")
    link._request("leaseAcquire", 5, holder="run 7", token="t", ttl=30)
    until(lambda: w.held == "run 7")
    until(lambda: "locked" in w.flex.text())
    assert not (w.record.isEnabled() or w.sweep.isEnabled() or w.folder.isEnabled())
    seen = w.rows.count
    until(lambda: w.rows.count > seen + 2)
    w.close()  # does not end the recorder under the run
    assert link.call("get_state")["lockin"]["connected"] and not server.station.instruments["recorder"].quitting
    link._request("leaseRelease", 5, token="t")
    link.close()
    again = window()
    assert not again.held and again.record.isEnabled()
    assert not w.warnings


@pytest.mark.parametrize("killed", ["uv", "python"])
def test_recording_survives_a_crash_of_its_starter(tmp_path, killed):
    port = free_port()
    code = ("import os, sys, time; from flex_lockin_recorder.service import Client; c = Client(int(sys.argv[1]));"
            "c.connect(sim=True); print(os.getpid(), flush=True); time.sleep(60)")
    starter = subprocess.Popen(["uv", "run", "--no-sync", "python", "-c", code, str(port)], stdout=subprocess.PIPE)
    pid = int(starter.stdout.readline())
    client = Client(port)
    client.call("configure", interval=0.2, folder=str(tmp_path / "log"))
    until(lambda: client.call("get_state")["lockin"]["receiving"])
    client.call("start_recording")
    if killed == "uv":
        starter.kill()
    else:
        os.kill(pid, signal.SIGTERM)  # TerminateProcess on Windows
    starter.wait(10)
    time.sleep(1.5)
    state = client.call("get_state", timeout=5)
    assert state["recording"] and state["rows"] > 3
    if killed == "uv":
        os.kill(pid, signal.SIGTERM)
    client.call("stop_recording")
    client.call("quit")
    client.close()


def free_port():
    """A free port whose next one, for the events, is free too."""
    while True:
        with socket.socket() as one, socket.socket() as two:
            one.bind(("127.0.0.1", 0))
            try:
                two.bind(("127.0.0.1", one.getsockname()[1] + 1))
                return one.getsockname()[1]
            except (OSError, OverflowError):
                continue


@pytest.mark.parametrize("module", ["flex_lockin_recorder.gui.app", "flex.gui.widgets"])
def test_the_window_uses_pyside_on_a_pc_that_also_has_pyqt(module, tmp_path):
    (tmp_path / "PyQt6").mkdir()
    (tmp_path / "PyQt6" / "__init__.py").write_text("raise SystemExit('PyQt6 was loaded')")
    done = subprocess.run([sys.executable, "-c", f"import {module}"], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "PYTHONPATH": str(tmp_path)})
    assert done.returncode == 0, done.stderr
