"""A demo run: ramp the source and record the current.

    flex run examples/demo/sweep.py -p top=3 --address tcp://localhost:39510
"""

import time


def run(station, top=3.0, points=21, dwell=0.3):
    source = station.source
    source.output("on")
    voltage, current = [], []
    try:
        for i in range(points):
            v = top * i / (points - 1)
            source.voltage(v)
            time.sleep(dwell)
            voltage.append(v)
            current.append(source.current())
            print(f"{v:.2f} V  {current[-1] * 1e3:.4f} mA", flush=True)
    finally:
        source.voltage(0)
        source.output("off")
    return {"voltage": voltage, "current": current}
