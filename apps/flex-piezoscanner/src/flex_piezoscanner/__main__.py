"""``python -m flex_piezoscanner``: the app (same options as ``flex-piezoscanner``).

Without a console, output goes to ``flex_piezoscanner.log`` next to config.yaml, and an
unhandled error is shown in a dialog.
"""

from __future__ import annotations

import argparse
import os
import sys
import traceback

from flex.appkit import AppRunning, AppServer

from . import PORT

os.environ.setdefault("PYQTGRAPH_QT_LIB", "PySide6")


def _log_path() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    folder = os.path.join(base, "Levylab", "PiezoScanner")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "flex_piezoscanner.log")


def _redirect_output() -> str | None:
    """Windowless start: stdout/stderr are None. Send them to a log file."""
    if sys.stderr is not None and sys.stdout is not None:
        return None
    path = _log_path()
    try:
        if os.path.exists(path) and os.path.getsize(path) > 2_000_000:
            os.replace(path, path + ".1")
        log = open(path, "a", encoding="utf-8", buffering=1)
    except OSError:
        return None
    sys.stdout = sys.stdout or log
    sys.stderr = sys.stderr or log
    import time
    print(f"\n=== PiezoScanner start {time.strftime('%Y-%m-%d %H:%M:%S')} ===", file=sys.stderr)
    return path


def _args(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="flex-piezoscanner",
                                 description="PiezoScanner: the DAQ cards, served to FLEX")
    ap.add_argument("--sim", action="store_true", help="the simulator instead of the cards")
    ap.add_argument("--headless", action="store_true", help="no window: serve until Ctrl+C")
    ap.add_argument("--port", type=int, default=PORT, help=f"port served to FLEX (default {PORT})")
    return ap.parse_args(argv)


def headless(args: argparse.Namespace) -> None:
    from .core import Engine, HardwareBusy, load_config, load_position, open_rig
    from .instrument import PiezoScanner

    config, problem = load_config()
    if problem:
        print(problem, file=sys.stderr)
    if args.sim:
        config.daq.simulate = True
    try:
        rig, _ = open_rig(config, fallback=False)
    except HardwareBusy as exc:
        sys.exit(str(exc))
    engine = Engine(rig, config, load_position(), remember=not rig.simulated)
    engine.start()
    try:
        server = AppServer("PiezoScanner", {"piezo": PiezoScanner("piezo", engine)}, args.port)
        server.wait()
        server.close()
    except AppRunning as exc:
        sys.exit(str(exc))
    finally:
        engine.stop()
        engine.shutdown()


def main(argv=None) -> int:
    args = _args(argv)
    if args.headless:
        headless(args)
        return 0
    log = _redirect_output()

    from PySide6.QtWidgets import QApplication, QMessageBox

    from flex.gui import theme

    app = QApplication(sys.argv[:1])
    app.setApplicationName("PiezoScanner")
    app.setOrganizationName("LevyLab")
    theme.use_icon(app, "flex_piezoscanner")

    def excepthook(kind, value, tb):
        text = "".join(traceback.format_exception(kind, value, tb))
        print(text, file=sys.stderr, flush=True)
        where = f"\n\nDetails were written to:\n{log}" if log else ""
        QMessageBox.critical(None, "PiezoScanner error", f"{kind.__name__}: {value}{where}")

    sys.excepthook = excepthook

    from .core import HardwareBusy
    from .gui.main_window import MainWindow

    try:
        window = MainWindow(port=args.port, simulate=args.sim)
    except (AppRunning, HardwareBusy) as exc:
        QMessageBox.warning(None, "PiezoScanner", str(exc))
        return 1
    except Exception as exc:  # noqa: BLE001 - startup failure: tell the user, don't vanish
        excepthook(type(exc), exc, exc.__traceback__)
        return 1
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
