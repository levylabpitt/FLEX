"""The text the Transport VIs store with the data: Control Experiment settings and Notes."""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path

CONTROL_EXPERIMENT = (Path(os.environ.get("LOCALAPPDATA", "")) / "Levylab" / "Control Experiment"
                      / "Control Experiment.json")
log = logging.getLogger("flex_lockin_recorder")


def control_experiment(path: str | Path = CONTROL_EXPERIMENT) -> dict:
    """The settings saved by Configure Experiment on this PC, or {} if there are none."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log.warning("Could not read %s: %s", path, e)
        return {}


def device_name(settings: dict) -> str | None:
    return settings.get("Experiment", {}).get("Device") or None


def file_properties(lockin, settings: dict, comments: str) -> dict[str, str]:
    properties = {"Notes": notes(lockin, settings, comments), "Igor Commands": ""}
    if settings.get("json"):
        properties["<ControlExperiment>"] = settings["json"]
    return properties


def notes(lockin, settings: dict, comments: str) -> str:
    experiment = settings.get("Experiment", {})
    lines = ["Device: ",
             f"  Device Name: {experiment.get('Device', '')}",
             f"  Computer: {os.environ.get('COMPUTERNAME', '')}",
             f"  User: {experiment.get('User', '')}",
             f"  Instrument: {experiment.get('Instrument', '')}",
             "  Description: |", *_indent(experiment.get("Device Description", "")),
             "", "Experiment: ",
             f"  Time: {datetime.now().astimezone().isoformat(timespec='milliseconds')}",
             "  Description: |", *_indent(comments),
             "", "Wiring: ", *_wiring(settings),
             "", "Lockin: ", *_lockin(lockin)]
    return "\r".join(lines) + "\r"


def _indent(text: str) -> list[str]:
    return [f"    {line}" for line in text.splitlines()]


def _wiring(settings: dict) -> list[str]:
    kh = settings.get("Wiring Configuration", {}).get("KH", {})
    pairs = zip(kh.get("Electrodes", []), kh.get("Labels", []), strict=False)
    return [f"- Electrode {electrode}: KH {i}, {label}"
            for i, (electrode, label) in enumerate(pairs, 1) if electrode]


def _lockin(lockin) -> list[str]:
    try:
        outputs, refs = lockin.get_ao_configs(), lockin.get_ref_configs()
        sampling, rate = lockin.get_sampling(), lockin.get_fs_out()
        return ["  AO: ",
                *(f"  - AO {o['Channel']}: amp = {o['Amplitude'] * 1e3:.3f} mV, "
                  f"DC = {o['Offset'] * 1e3:.3f} mV, f = {o['Frequency']:.2f} Hz, "
                  f"phi = {o['Phase']:.2f}°, {o['Function']}" for o in outputs),
                "  REF: ",
                *(f"  - Lockin {r['Channel']}: f = {r['Frequency']:.2f} Hz, phi = {r['Phase']:.2f}°, "
                  f"TC = {r['TC']:.2f} s, order = {r['Roll-Off']} " for r in refs if r.get("Enable?", True)),
                "  Sampling: ",
                f"  - Fs: {sampling['Fs']:.6f}",
                f"  - N: {sampling['#s']}",
                f"  - FsOut: {rate:.6f}"]
    except Exception as e:
        log.warning("Could not read the lock-in settings for the notes: %r", e)
        return [f"  settings could not be read: {e!r}"]
