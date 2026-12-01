"""``flex-mcp``: start the FLEX MCP server on stdio."""

from __future__ import annotations

import argparse
import shutil
import sys
from importlib.resources import files
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="flex-mcp",
        description="FLEX MCP server: lets an AI agent read this PC's station and submit runs, "
                    "which wait for a person's approval. An MCP client starts it; it speaks stdio.")
    parser.add_argument("--config", help="flex.toml to use (default: the active one)")
    parser.add_argument("--station", default="", help="station address, e.g. tcp://ppms-pc:29500")
    parser.add_argument("--runner", default="", help="runner address, e.g. tcp://ppms-pc:29510")
    parser.add_argument("--token", default=None, help="the station's [server] token, for another PC")
    parser.add_argument("--install-skill", metavar="DIR", nargs="?", const=str(Path.home() / ".claude" / "skills"),
                        help="copy the flex-run skill into a skills folder (default: ~/.claude/skills) and exit")
    args = parser.parse_args()

    if args.install_skill:
        target = Path(args.install_skill) / "flex-run"
        shutil.copytree(str(files("flex_mcp").joinpath("skills/flex-run")), target, dirs_exist_ok=True)
        print(f"Installed the flex-run skill in {target}", file=sys.stderr)
        return

    import logging

    from flex_mcp.bench import Bench
    from flex_mcp.server import build

    logging.getLogger("flex").setLevel(logging.WARNING)  # stderr is the client's log: keep it quiet

    build(Bench(args.config, station=args.station, runner=args.runner, token=args.token)).run()


if __name__ == "__main__":
    main()
