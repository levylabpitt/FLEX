"""``python -m flex_lockin_recorder``: the window or, with ``--headless``, the recorder behind it."""

import argparse

from flex_lockin_recorder import PORT


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Record the Multichannel Lock-in, and take sweeps.")
    ap.add_argument("--sim", action="store_true", help="a simulated lock-in instead of the real one")
    ap.add_argument("--headless", action="store_true", help="no window: serve until Ctrl+C")
    ap.add_argument("--port", type=int, default=PORT, help=f"port served to FLEX (default {PORT})")
    ap.add_argument("--exit-when-idle", action="store_true", help=argparse.SUPPRESS)  # started by the window
    args = ap.parse_args(argv)
    if args.headless:
        from flex_lockin_recorder.service import run

        run(args.port, args.sim, args.exit_when_idle)
    else:
        from flex_lockin_recorder.gui.app import run

        run(args.port, args.sim)


if __name__ == "__main__":
    main()
