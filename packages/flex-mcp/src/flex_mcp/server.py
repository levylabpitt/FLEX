"""ELVIS, the Experimental Lab Virtual Intelligence System: FLEX's MCP server.

:class:`flex_mcp.bench.Bench` as tools an AI agent can call, with ELVIS's persona
(``elvis.md``) as the server's instructions, so whichever AI app connects (Claude,
or any other MCP client) talks to the person as ELVIS. Run it with ``flex-mcp``
(stdio); it talks to the FLEX station and runner on this PC.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from importlib.resources import files
from typing import Annotated, Any, Literal

from mcp.server.elicitation import ElicitationResult
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.resolve import Elicit, Resolve
from pydantic import Field, create_model

from flex_mcp.bench import Bench

NAME = "ELVIS"
TITLE = "ELVIS, the Experimental Lab Virtual Intelligence System (FLEX)"
#: Who ELVIS is and how it works: the server's instructions to the AI.
INSTRUCTIONS = files("flex_mcp").joinpath("elvis.md").read_text(encoding="utf-8")
#: The choice a person picks to answer in their own words.
OWN_ANSWER = "Something else (I'll write it)"


def _question(question: str, options: list[str], ctx: Context) -> Elicit[Any] | None:
    """Show the question as a multiple choice in the person's app, when the app can."""
    caps = ctx.client_capabilities
    if caps is None or caps.elicitation is None:
        return None  # the app cannot show one: ask_user says to ask in chat
    choices = tuple(dict.fromkeys([*(o.strip() for o in options if o.strip()), OWN_ANSWER]))
    answer = create_model(
        "Answer",
        choice=(Literal[choices], Field(title="Your answer")),
        details=(str, Field(default="", title="Details (optional)")),
    )
    return Elicit(question, answer)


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
    server = MCPServer(NAME, title=TITLE, instructions=INSTRUCTIONS)

    @server.tool()
    def ask_user(question: str, options: list[str],
                 answer: Annotated[ElicitationResult[Any], Resolve(_question)]) -> dict[str, Any]:
        """Ask the person one multiple-choice question, when the request leaves something
        open (an instrument, a channel, a range, a value that reaches the sample). Give
        2 to 5 short options, the recommended one first with "(recommended)"; the person
        can always answer in their own words. If the app cannot show choices, this says
        so: then ask the same question in chat as lettered options (A, B, C...)."""
        if answer.action == "accept" and answer.data is None:
            letters = "  ".join(f"{chr(65 + i)}) {o}" for i, o in enumerate(options))
            return {"shown": False,
                    "do_this": "This app cannot show choices. Ask the question in chat, as "
                               f"lettered options, and accept a reply of one letter: {question}  "
                               f"{letters}  {chr(65 + len(options))}) Something else"}
        if answer.action != "accept":
            return {"shown": True, "answered": False,
                    "note": f"The person {answer.action}d the question. Do not guess: ask in "
                            "chat what they want, or stop."}
        data = answer.data.model_dump()
        own = data["choice"] == OWN_ANSWER
        return {"shown": True, "answered": True,
                "choice": data["details"] if own and data["details"] else data["choice"],
                "details": "" if own else data["details"]}

    @server.tool()
    @_explained
    def docs(topic: str = "", query: str = "") -> dict[str, Any]:
        """FLEX's documentation and each installed app's guide and README. With no
        arguments: the list of pages. `topic`: one page, by its id or a word of its title
        (e.g. "configuration", "apps/dscan/readme"). `query`: the pages that mention all
        its words, with those lines. Use it to answer questions about FLEX, a driver or an
        app, and say which page the answer comes from."""
        return bench.docs(topic, query)

    @server.tool()
    @_explained
    def open_live_view(instrument: str = "", iv_ai: int | None = None, iv_ao: int | None = None,
                       points_per_buffer: int = 20) -> dict[str, Any]:
        """Open the lock-in's live viewer in a window on this PC, when the user asks to see
        the lock-in's data live (e.g. while a sweep runs). It only reads the lock-in's
        stream: no run, no approval. Without iv_ai/iv_ao it shows the latest AI buffers and
        each channel's mean over time; with both, an I-V curve, AI `iv_ai` against AO
        `iv_ao`, drawn as the sweep runs. `instrument` only if the station has several
        lock-ins. Open it before submitting the sweep's run, so the whole sweep shows."""
        if (iv_ai is None) != (iv_ao is None):
            raise ValueError("give both iv_ai and iv_ao for an I-V view, or neither")
        iv = (iv_ai, iv_ao) if iv_ai is not None else None
        return bench.open_live_view(instrument, iv, points_per_buffer)

    @server.prompt(title="Talk to ELVIS")
    def elvis(request: str = "") -> str:
        """Start a conversation with ELVIS, the lab's assistant, optionally with a request."""
        opening = ("Introduce yourself as ELVIS in one line, with the station you are on, "
                   "and ask what I would like to do.")
        return INSTRUCTIONS + "\n\n---\n\n" + (request or opening)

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
