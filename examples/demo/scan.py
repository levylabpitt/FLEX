"""A demo two-axis scan, recorded as a measurement: the dashboard's Live page plots
it as it runs (traces, map, cut).

    flex run examples/demo/scan.py --address tcp://localhost:39510
"""

from flex_exp import Experiment, Scan, sweep


def run(station, gates=7, points=31, dwell=0.05):
    source, gate = station.source, station.gate
    source.output("on")
    try:
        with Experiment(name="demo scan", cell_log=False, notify=False) as exp:
            Scan(
                sweep(gate.voltage, [-1.5 + 3 * i / (gates - 1) for i in range(gates)], name="gate", unit="V"),
                sweep(source.voltage, [3 * i / (points - 1) for i in range(points)], delay=dwell,
                      name="bias", unit="V"),
            ).measure(current=source.current).run(exp, name="bias against gate", progress=False)
    finally:
        source.voltage(0)
        gate.voltage(0)
        source.output("off")
