"""Headless GUI smoke test in simulation: start, run some actions, screenshot every tab.

    uv run scripts/gui_smoke.py [out_dir] [--steps steps.py]

Uses the offscreen Qt platform; screenshots go to out_dir (default data/gui_smoke).
"""

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

import pyqtgraph as pg
from PySide6.QtWidgets import QApplication

from pulseshaping.gui.app import MainWindow


def pump(app, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_idle(app, win, timeout=600):
    end = time.monotonic() + timeout
    pump(app, 0.3)
    while win.sys._callbacks and time.monotonic() < end:
        pump(app, 0.1)


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    out = Path(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else \
        Path(__file__).resolve().parents[1] / "data" / "gui_smoke"
    out.mkdir(parents=True, exist_ok=True)
    pg.setConfigOptions(antialias=True, background="w", foreground="k")
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    win = MainWindow(sim=True)
    win.resize(1500, 950)
    win.show()
    pump(app, 1.0)
    wait_idle(app, win)
    pump(app, 1.5)
    if "--steps" in sys.argv:
        code = Path(sys.argv[sys.argv.index("--steps") + 1]).read_text()
        exec(code, {"app": app, "win": win, "pump": pump, "wait_idle": wait_idle, "out": out})
    for i in range(win.tabs.count()):
        win.tabs.setCurrentIndex(i)
        pump(app, 0.8)
        name = win.tabs.tabText(i).lower()
        win.grab().save(str(out / f"tab_{i}_{name}.png"))
    print("log:\n" + win.log_panel.toPlainText())
    win.sys.shutdown(reset_slm=True)
    print(f"screenshots in {out}")


if __name__ == "__main__":
    main()
