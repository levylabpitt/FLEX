"""Shortcuts that start the app: created as real .lnk files, in a folder of the test's own."""

import os
import sys
from pathlib import Path

import pytest

from flex import shortcuts

pytestmark = pytest.mark.skipif(os.name != "nt", reason="shortcuts are a Windows feature")


def _read(link: Path) -> dict:
    import subprocess

    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:FLEX_LNK); "
         "$s.TargetPath; $s.Arguments; $s.IconLocation"],
        capture_output=True, text=True, check=True, env={**os.environ, "FLEX_LNK": str(link)},
    ).stdout.splitlines()
    return {"target": out[0], "arguments": out[1], "icon": out[2]}


def test_the_icon_ships_with_the_package():
    assert shortcuts.icon_path().exists()
    assert shortcuts.icon_path().with_suffix(".png").exists()


def test_create_then_remove(tmp_path):
    (link,) = shortcuts.create(into=[tmp_path])
    assert link == tmp_path / "FLEX.lnk" and link.exists()
    made = _read(link)
    assert Path(made["target"]) == Path(sys.executable).with_name("pythonw.exe")  # no console
    assert made["arguments"] == "-m flex app"
    assert made["icon"].startswith(str(shortcuts.icon_path()))
    shortcuts.create(into=[tmp_path])  # creating again replaces it
    assert shortcuts.remove(into=[tmp_path]) == [link] and not link.exists()
    assert shortcuts.remove(into=[tmp_path]) == []


def test_a_folder_with_spaces_and_quotes_is_fine(tmp_path):
    folder = tmp_path / "Jane O'Neil Desktop"
    folder.mkdir()
    (link,) = shortcuts.create(into=[folder])
    assert link.exists()


def test_an_app_gets_its_own_shortcut(tmp_path):
    from flex.components import apps

    if "pulse-shaper" not in apps():
        pytest.skip("the pulse shaper app is not installed")
    (link,) = shortcuts.create(into=[tmp_path], app="pulse-shaper")
    assert link.name == "Pulse shaper.lnk" and _read(link)["arguments"] == "-m flex_pulse_shaper"
    icon = shortcuts.icon_path(apps()["pulse-shaper"])
    assert icon.exists() and icon != shortcuts.icon_path() and _read(link)["icon"].startswith(str(icon))
    assert shortcuts.remove(into=[tmp_path], app="pulse-shaper") == [link]
