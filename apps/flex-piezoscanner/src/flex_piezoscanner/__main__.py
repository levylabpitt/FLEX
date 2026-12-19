"""Entry point: ``python -m flex_piezoscanner`` or ``flex-piezoscanner`` (no console).

::

    flex-piezoscanner                # the window; serves the scanner to FLEX on port 29520
    flex-piezoscanner --sim          # the simulator
    flex-piezoscanner --headless     # no window (overnight runs): serves until Ctrl+C
    flex-piezoscanner --port 29530   # another port; --port 0: not served to FLEX

Without a console, output goes to ``flex_piezoscanner.log`` next to config.yaml,
and an unhandled error is shown in a dialog instead of vanishing.
"""

from __future__ import annotations

import argparse
import os
import sys
import traceback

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
    from .serving import PORT

    ap = argparse.ArgumentParser(prog="flex-piezoscanner", description="PiezoScanner: owns the DAQ "
                                 "cards and serves the scanner to FLEX on its port")
    ap.add_argument("--sim", action="store_true", help="the simulator instead of the cards")
    ap.add_argument("--headless", action="store_true", help="no window: serve the scanner until Ctrl+C")
    ap.add_argument("--port", type=int, default=PORT, help=f"port served to FLEX (default {PORT}; 0: none)")
    return ap.parse_args(argv)


def headless(args: argparse.Namespace) -> int:
    """The scanner without a window: the same engine, served to FLEX, until Ctrl+C."""
    import threading

    from .core import HardwareBusy, load_config, load_position, open_rig
    from .core.engine import Engine
    from .serving import AppRunning, serve

    config, problem = load_config()
    if problem:
        print(problem, file=sys.stderr)
    if args.sim:
        config.daq.simulate = True
    try:
        rig, _ = open_rig(config, owner="PiezoScanner (headless)", fallback=False)
    except HardwareBusy as exc:
        print(exc, file=sys.stderr)
        return 1
    engine = Engine(rig, config, load_position(), remember=not rig.simulated)
    engine.start()
    try:
        inst, server = serve(engine, config, port=args.port or None)
    except AppRunning as exc:
        print(exc, file=sys.stderr)
        engine.shutdown()
        return 1
    print(f"PiezoScanner ({'simulator' if rig.simulated else 'DAQ cards'}) serving on "
          f"{server.address}. Ctrl+C to stop.", flush=True)
    done = threading.Event()
    try:
        while not done.wait(0.5):
            pass
    except KeyboardInterrupt:
        pass
    finally:
        server.close()
        inst.close()
        engine.stop()
        engine.shutdown()
    return 0


def main(argv=None) -> int:
    args = _args(argv)
    if args.headless:
        return headless(args)
    log = _redirect_output()

    from PySide6.QtWidgets import QApplication, QMessageBox

    app = QApplication(sys.argv[:1])
    app.setApplicationName("PiezoScanner")
    app.setOrganizationName("LevyLab")

    def excepthook(kind, value, tb):
        text = "".join(traceback.format_exception(kind, value, tb))
        print(text, file=sys.stderr, flush=True)
        where = f"\n\nDetails were written to:\n{log}" if log else ""
        QMessageBox.critical(None, "PiezoScanner error", f"{kind.__name__}: {value}{where}")

    sys.excepthook = excepthook

    from .core import HardwareBusy
    from .gui.main_window import MainWindow

    try:
        window = MainWindow(port=args.port or None, simulate=args.sim)
    except HardwareBusy as exc:
        QMessageBox.warning(None, "PiezoScanner", str(exc))
        return 1
    except Exception as exc:  # noqa: BLE001 - startup failure: tell the user, don't vanish
        excepthook(type(exc), exc, exc.__traceback__)
        return 1
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
