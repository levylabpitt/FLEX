"""The FLEX MCP server: :class:`flex_mcp.bench.Bench` as tools an AI agent can call.

Run it with ``flex-mcp`` (stdio). An MCP client such as Claude starts it and
talks to it; it talks to the FLEX station and runner on this PC.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from flex_mcp.bench import Bench

INSTRUCTIONS = """\
FLEX runs a laboratory station: real instruments on a real bench. You can look at the
station freely, and you change it only by submitting a run.

How to carry out a measurement the user describes:
1. Call `station` to see which instruments there are, with their parameters, operations,
   units and limits. Never assume an instrument or a name; use what `station` returns.
2. Call `guide` once and follow it when you write the script.
3. Call `submit_run` with the script. It normally comes back "pending": a person has to
   approve it in the FLEX dashboard before it starts. Tell the user it is waiting and
   what it will do, in plain words, including the largest values it will apply.
4. Call `wait_for_run` until it has ended, then report the result and where the data is.

You cannot set a parameter or call a write operation directly, and you cannot approve a
run. If a value is outside the station's limits the run fails at that line; do not look
for a way around a limit, tell the user. If anything looks wrong, call `make_safe`.
"""


def _explained(fn: Callable) -> Callable:
    """A tool whose failures tell the agent why. The reason is the useful part ("5.0 is
    outside [-2, 2]", "source is in use by run ..."), and the SDK hides it otherwise."""
    @functools.wraps(fn)
    def tool(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            reason = e.args[0] if isinstance(e, KeyError) and e.args else e
            raise ToolError(f"{type(e).__name__}: {reason}") from e

    return tool


def build(bench: Bench | None = None) -> MCPServer:
    bench = bench or Bench()
    server = MCPServer("FLEX", instructions=INSTRUCTIONS)

    @server.tool()
    @_explained
    def station() -> dict[str, Any]:
        """The station as it is now: every instrument with its parameters (unit, limits, last
        value) and operations (signature, whether it changes the instrument, limits), which
        run has control if any, and instruments that failed to load. Start here."""
        return bench.describe()

    @server.tool()
    @_explained
    def guide() -> str:
        """How to write a FLEX run script (its shape, recording data, cleanup, what to avoid),
        followed by a guide for each installed app's instruments, such as the pulse shaper:
        how to translate a request into its operations and check the result. Read it before
        the first `submit_run`."""
        return bench.guide()

    @server.tool()
    @_explained
    def read_parameter(instrument: str, parameter: str) -> dict[str, Any]:
        """Read one parameter from an instrument now, for example a temperature. Reading is
        always allowed, including while a run has control."""
        return bench.read(instrument, parameter)

    @server.tool()
    @_explained
    def read_operation(instrument: str, operation: str, args: list[Any] | None = None,
                       kwargs: dict[str, Any] | None = None) -> Any:
        """Call a driver operation that only reads (one that `station` lists with
        changes_the_instrument false), for example get_ai(1). Operations that change the
        instrument are refused here: they go in a run."""
        return bench.call_read(instrument, operation, args, kwargs)

    @server.tool()
    @_explained
    def submit_run(script: str, params: dict[str, Any] | None = None, name: str = "") -> dict[str, Any]:
        """Submit a Python script defining run(station, **params) to the station's runner.
        `params` are passed to run(). `name` is a short title a person will see when asked to
        approve it. The run normally waits for a person's approval and has not touched any
        instrument until then. Returns its id and status."""
        return bench.submit(script, params, name)

    @server.tool()
    @_explained
    def wait_for_run(run_id: str, timeout_seconds: float = 60) -> dict[str, Any]:
        """Wait until a run has ended or `timeout_seconds` have passed (at most 600), then
        return its status, result, error and log. Call it again if the run is still pending
        or running."""
        return bench.wait(run_id, timeout_seconds)

    @server.tool()
    @_explained
    def run_status(run_id: str, since_line: int = 0) -> dict[str, Any]:
        """A run's status, result, error and the log lines after `since_line`, without
        waiting."""
        return bench.run(run_id, since_line)

    @server.tool()
    @_explained
    def recent_runs(limit: int = 10) -> list[dict[str, Any]]:
        """The most recent runs on this station, newest first."""
        return bench.runs(limit)

    @server.tool()
    @_explained
    def abort_run() -> dict[str, Any]:
        """Stop the run in progress. Its own cleanup runs, then the station puts every
        instrument in its safe state."""
        return bench.abort()

    @server.tool()
    @_explained
    def make_safe() -> dict[str, Any]:
        """Put every instrument in its safe state (outputs off or at zero, as the station
        defines it). Always accepted, also during someone else's run. Use it when something
        looks wrong."""
        return bench.safe()

    @server.tool()
    @_explained
    def recent_experiments(limit: int = 10) -> list[dict[str, Any]]:
        """Recorded experiments, newest first: who, when, on which station."""
        return bench.experiments(limit)

    @server.tool()
    @_explained
    def experiment(experiment_id: str) -> dict[str, Any]:
        """One experiment: its measurements with the location of each data file, the
        instruments it used, and its notes."""
        return bench.experiment(experiment_id)

    return server
