"""Start Menu and Desktop shortcuts that start the FLEX app with a double click.

A shortcut runs ``pythonw -m flex app`` with the Python that FLEX is installed
in, so it has no console window and keeps working when FLEX is updated in
place. Windows only.
"""

from __future__ import annotations

import os
import subprocess
import sys
from importlib.resources import files
from pathlib import Path

NAME = "FLEX"
#: Groups the app's window under its own taskbar button, with the shortcut's icon.
APP_ID = "LevyLab.FLEX"


def icon_path(app: dict | None = None) -> Path:
    """FLEX's icon, or that of an app (its entry in ``flex.components.apps``) which has one."""
    if app and app["icon"]:
        return Path(str(files(app["module"]).joinpath(app["icon"])))
    return Path(str(files("flex.dashboard").joinpath("icon.ico")))


def folders(*, desktop: bool = True) -> list[Path]:
    """Where the shortcuts go: the user's Start Menu, and the Desktop."""
    found = [Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs"]
    if desktop:
        # ask Windows: the Desktop is often redirected (OneDrive)
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
            capture_output=True, text=True, check=True, creationflags=_no_window(),
        ).stdout.strip()
        if out:
            found.append(Path(out))
    return found


def create(into: list[Path] | None = None, *, desktop: bool = True, app: str = "") -> list[Path]:
    """Create (or replace) the shortcuts; returns the files written. ``app``: an installed
    FLEX app (see ``flex apps``) instead of FLEX itself."""
    _windows_only()
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.exists():
        raise FileNotFoundError(f"{pythonw} not found: this Python cannot start an app without a console")
    name, args, about = NAME, "-m flex app", "FLEX: this PC's station, runner and dashboard"
    info = None
    if app:
        from flex.components import ComponentError, apps

        info = apps().get(app)
        if info is None:
            raise ComponentError(f"No app '{app}' (installed: {', '.join(sorted(apps())) or 'none'})")
        name, args, about = info["title"], f"-m {info['module']}", info["description"] or info["title"]
    written = []
    for folder in into if into is not None else folders(desktop=desktop):
        link = folder / f"{name}.lnk"
        script = (
            "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:FLEX_LNK); "
            "$s.TargetPath = $env:FLEX_TARGET; $s.Arguments = $env:FLEX_ARGS; "
            "$s.IconLocation = $env:FLEX_ICON; $s.WorkingDirectory = $env:USERPROFILE; "
            "$s.Description = $env:FLEX_ABOUT; $s.Save()"
        )
        # values travel in the environment, so nothing needs quoting for PowerShell
        env = {**os.environ, "FLEX_LNK": str(link), "FLEX_TARGET": str(pythonw), "FLEX_ARGS": args,
               "FLEX_ICON": str(icon_path(info)), "FLEX_ABOUT": about}
        subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True, env=env,
                       capture_output=True, creationflags=_no_window())
        written.append(link)
    return written


def remove(into: list[Path] | None = None, *, app: str = "") -> list[Path]:
    """Delete the shortcuts; returns the files removed."""
    _windows_only()
    name = NAME
    if app:
        from flex.components import apps

        name = apps().get(app, {}).get("title", app)
    removed = []
    for folder in into if into is not None else folders():
        link = folder / f"{name}.lnk"
        if link.exists():
            link.unlink()
            removed.append(link)
    return removed


def _windows_only() -> None:
    if os.name != "nt":
        raise OSError("Shortcuts are a Windows feature; on other systems run `flex app` directly")


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)
