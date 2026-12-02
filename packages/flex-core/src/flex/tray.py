"""The FLEX app: this PC's station, runner and dashboard behind a tray icon,
with the dashboard in a window of its own.

It is ``flex serve`` without a console. Everything runs in this one process,
so "Quit FLEX" stops the station too (a run in progress is aborted first,
with its cleanup). Closing the window only hides it; the station keeps
running and the tray icon brings the window back.

Starting the app a second time never starts a second station. If the first
one has a window, that window comes to the front. If FLEX is running without
one (``flex serve``), the second start opens a window onto it and nothing
else; closing that window leaves the station running.

The window is a system web view showing the same page a browser would
(pywebview; on Windows it uses WebView2). Without pywebview installed, the
tray icon opens the dashboard in the browser instead.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import pystray
from PIL import Image, ImageDraw

from flex.host import DASHBOARD_PORT, Host, serve_dashboard
from flex.shortcuts import APP_ID, icon_path
from flex.station import listening

_COLORS = {"down": "#8a8f98", "up": "#2ea043", "attention": "#d29922", "busy": "#388bfd"}


def _state(s: dict) -> str:
    if not s["station"]:
        return "attention" if s.get("error") else "down"
    if s["failed"] or s.get("pending") or (s["runner_enabled"] and not s["runner"]):
        return "attention"
    return "busy" if s["run"] else "up"


def _summary(s: dict) -> str:
    if not s["station"]:
        return "station did not start" if s.get("error") else "station stopped"
    station = "station running"
    if s["failed"]:
        station += f", {len(s['failed'])} instrument(s) failed"
    if not s["runner_enabled"]:
        return station
    runner = f"running {s['run']['name'] or s['run']['id']}" if s["run"] else "runner idle"
    if s.get("pending"):
        runner += f", {s['pending']} run(s) waiting for approval"
    return f"{station}, {runner}"


def _image(color: str) -> Image.Image:
    """The FLEX icon with the station's state as a dot in its corner."""
    image = Image.open(icon_path().with_suffix(".png")).convert("RGBA").resize((64, 64), Image.LANCZOS)
    draw = ImageDraw.Draw(image)
    draw.ellipse((42, 42, 63, 63), fill="#ffffff")
    draw.ellipse((45, 45, 60, 60), fill=color)
    return image


def _on_ui_thread(window, action) -> None:
    """Run ``action(form)`` on the window's own thread (Windows). A window may only be
    touched from the thread that created it; from any other it has to be asked."""
    with contextlib.suppress(Exception):
        from System import Action  # .NET, loaded by pywebview on Windows

        form = window.native
        form.BeginInvoke(Action(lambda: action(form)))


def _brand_window(window) -> None:
    """Give the window the FLEX icon (Windows; elsewhere the toolkit's default stays)."""
    def set_icon(form):
        from System.Drawing import Icon

        form.Icon = Icon(str(icon_path()))

    _on_ui_thread(window, set_icon)


def _startup_script() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup/FLEX.vbs"


def _toggle_startup() -> None:
    path = _startup_script()
    if path.exists():
        path.unlink()
        return
    lines = ['Set sh = CreateObject("WScript.Shell")']
    if os.environ.get("FLEX_CONFIG"):
        lines.append(f'sh.Environment("Process")("FLEX_CONFIG") = "{os.environ["FLEX_CONFIG"]}"')
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    lines.append(f'sh.Run """{pythonw}"" -m flex app --hidden", 0')  # at login: tray only
    path.write_text("\r\n".join(lines), encoding="utf-8")


def _wait_for(port: int, seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while not listening(port) and time.monotonic() < deadline:
        time.sleep(0.1)


def _show_running(url: str) -> bool:
    """Ask the FLEX already on this port to show its window; False if it has none."""
    request = urllib.request.Request(f"{url}/api/app/show", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=3) as reply:
            return bool(json.load(reply).get("shown"))
    except Exception:
        return False


def _view_only(url: str) -> None:
    """A window onto a FLEX that is already running, and nothing else."""
    webview, window = _window(url, hidden=False)
    if window is None:
        webbrowser.open(url)
        return
    window.events.shown += lambda: _brand_window(window)
    webview.start()


def _window(url: str, hidden: bool):
    """The dashboard's own window, or None when pywebview is not installed."""
    try:
        import webview
    except ImportError:
        return None, None
    window = webview.create_window("FLEX", url, width=1360, height=880, min_size=(900, 600),
                                   hidden=hidden, background_color="#0d0e13", text_select=True)
    return webview, window


def run(port: int = DASHBOARD_PORT, *, hidden: bool = False, config: str | None = None) -> None:
    """``hidden``: start with the tray icon only (used at login)."""
    if sys.stdout is None:  # started by pythonw: no console to write to
        sys.stdout = sys.stderr = open(os.devnull, "w")
    url = f"http://127.0.0.1:{port}"
    if os.name == "nt":  # its own taskbar button, not Python's
        import ctypes

        with contextlib.suppress(Exception):
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)

    if listening(port):  # FLEX is already running on this PC: show it, do not start another
        if not _show_running(url) and not hidden:
            _view_only(url)
        return

    host = Host(config)
    dashboard = serve_dashboard(host, port)
    threading.Thread(target=host.start, daemon=True).start()
    _wait_for(port)
    # the opening animation plays on this first load only, and not when starting hidden
    webview, window = _window(url if hidden else f"{url}/?splash=1", hidden)
    quitting = threading.Event()

    def open_app():
        if window is None:
            webbrowser.open(url)
            return
        window.show()
        window.restore()
        _on_ui_thread(window, lambda form: form.Activate())  # in front of other windows

    host.show_window = open_app

    def on_closing():  # the window's close button hides it; "Quit FLEX" ends the app
        if quitting.is_set():
            return True
        window.hide()
        return False

    def in_background(fn):
        return lambda: threading.Thread(target=fn, daemon=True).start()

    def quit_app(icon):
        quitting.set()
        host.stop()
        dashboard.should_exit = True
        icon.stop()
        if window is not None:
            window.destroy()

    from flex import components

    def start_app(name: str):
        def start():
            try:
                components.launch_app(name, host.config_path)
            except Exception as e:
                host.log.error("Could not start %s: %s", name, e)
        return start

    installed = components.apps()
    app_items = [pystray.MenuItem(info["title"], start_app(name)) for name, info in installed.items()]
    menu = pystray.Menu(
        pystray.MenuItem("Open FLEX", open_app, default=True),
        pystray.MenuItem("Open in browser", lambda: webbrowser.open(url)),
        *([pystray.Menu.SEPARATOR, *app_items] if app_items else []),
        pystray.MenuItem(lambda item: _summary(host.status()), None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Restart station", in_background(host.restart)),
        pystray.MenuItem("Stop station", in_background(host.stop)),
        pystray.MenuItem("Start with Windows", _toggle_startup, visible=os.name == "nt",
                         checked=lambda item: _startup_script().exists()),
        pystray.MenuItem("Quit FLEX", quit_app),
    )
    icon = pystray.Icon("flex", _image(_COLORS["down"]), "FLEX", menu)

    def watch(icon):
        icon.visible = True
        shown = None
        while icon.visible and not quitting.is_set():
            status = host.status()
            state = _state(status)
            if state != shown:
                icon.icon, shown = _image(_COLORS[state]), state
            icon.title = f"FLEX: {_summary(status)}"
            icon.update_menu()
            time.sleep(3)

    if window is None:  # no window toolkit: the icon owns the main thread
        if not hidden:
            webbrowser.open(url)
        icon.run(watch)
        return
    window.events.closing += on_closing
    window.events.shown += lambda: _brand_window(window)
    # the window toolkit needs the main thread, so the icon runs beside it
    threading.Thread(target=icon.run, args=(watch,), daemon=True).start()
    webview.start()
    if not quitting.is_set():  # the window went away some other way: do not leave a station behind
        quit_app(icon)
