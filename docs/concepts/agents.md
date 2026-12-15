# AI agents

An AI agent can carry out a measurement on a FLEX station: the user describes
it, the agent reads the station, writes a run script and submits it, a person
approves it, and the agent reports the result. This page describes the two
pieces that make that possible and what an agent is and is not allowed to do.

## The two pieces

**The MCP server** (`flex-mcp`) gives an agent access to the station. MCP is
the protocol that assistants such as Claude use to call tools. The server is
a client of the station and the runner, like the dashboard and the `flex`
command, so every rule of the station applies to the agent too: limits, the
run lease, the safe state.

**The skill** (`flex-run`) tells an agent how to write a good run script: its
shape, how to record data, how to wait for an instrument, what to put in the
cleanup, and what to avoid. The MCP server hands the same text to any agent
that asks through its `guide` tool, so an agent without skill support gets it
too, followed by the guide of each installed app (the pulse shaper's explains
how to turn "filter out everything below 700 nm" into its operations; see
[Apps](apps.md#a-guide-for-ai-agents)).

## ELVIS

The server presents itself as **ELVIS**, the Experimental Lab Virtual
Intelligence System. Its instructions (`flex_mcp/elvis.md`) give whichever AI
connects a persona, a way of working on the station, and one rule above the
others: when a request leaves something open (an instrument, a channel, a
range, a value that reaches the sample), ask instead of guessing, as a
multiple-choice question.

The persona lives in the server, not in one AI app, so any MCP client becomes
ELVIS: Claude Desktop, Claude Code, VS Code, Cursor, LM Studio and others. Each
app decides how closely it follows server instructions; the tools and the
safety rules are the same everywhere. ELVIS says which AI model it runs on if
asked.

In apps that support it (MCP *elicitation*), `ask_user` shows the question as a
form with the choices and a box for an answer in the person's own words. In
apps that don't, it tells the AI to ask in chat with lettered options, so a
reply of "B" is enough. The `elvis` prompt (in Claude Desktop: the **+** menu,
"Talk to ELVIS") starts a conversation with ELVIS.

## What an agent can do

| Tool | Does |
|---|---|
| `station` | Describes the station: instruments, parameters with units and limits, operations and whether they change the instrument, who has control |
| `guide` | Returns the guide to writing a run script |
| `docs` | Lists, opens and searches FLEX's documentation and each installed app's guide and README |
| `ask_user` | Asks the person a multiple-choice question |
| `open_live_view` | Opens the lock-in's live viewer (buffers, or an I-V curve) in a window on the lab PC. It only reads, so it needs no run |
| `read_parameter` | Reads one parameter |
| `read_operation` | Calls an operation that only reads |
| `submit_run` | Submits a script. It waits for a person's approval |
| `wait_for_run`, `run_status`, `recent_runs` | Follow a run: status, log, result |
| `abort_run` | Stops the run in progress |
| `make_safe` | Puts every instrument in its safe state |
| `recent_experiments`, `experiment` | Reads the records: what was measured and where the data files are |

## What an agent cannot do

- **Set a parameter or call a write operation directly.** There is no tool
  for it. Everything that changes an instrument goes into a run, so it is
  written down, approved, held under the run lease, and followed by the safe
  state if it fails.
- **Approve a run.** There is no tool for it.
- **Exceed a limit.** A value outside the driver's or the station's limits
  raises an error in the run at that line, and the run fails.
- **Reach an instrument's raw commands.** The station does not expose them
  to any client.

## Approval

A run submitted by an agent does not start. It is stored with the status
`pending` and has not touched any instrument. A person reads the script and
decides:

- in the dashboard: the Runs tab shows the script with **Approve and start**
  and **Reject**; the sidebar and the tray icon show that a run is waiting;
- or in a terminal: `flex runs`, then `flex approve <run id>` or
  `flex reject <run id> --reason "..."`.

An approved run behaves like any other run. A rejected run never starts, and
the agent is told it was rejected and why.

Which runs wait is set in `flex.toml`:

```toml
[runner]
approval = ["mcp"]     # the default: runs from an AI agent wait
```

`approval = []` lets agent runs start at once. Do that only on a station
where nothing can be damaged.

The approval is a procedure, not a lock. The runner cannot tell a person
from a program, so an agent that has also been given a terminal on the lab
PC could run `flex approve` itself. Give an agent the MCP server and nothing
else on that PC. The limits and the safe state are what hold regardless, so
set them for every instrument an agent may use.

## Setting it up

Install the package on the lab PC, from the same checkout as FLEX:

```powershell
pip install -e "$env:LOCALAPPDATA\flex\src\packages\flex-mcp"
```

Then register the server with the assistant. For Claude Code:

```powershell
claude mcp add elvis -- flex-mcp
```

For Claude Desktop, or any client configured with JSON:

```json
{
  "mcpServers": {
    "elvis": { "command": "flex-mcp" }
  }
}
```

If `flex-mcp` was installed in a virtual environment, give the full path to
`flex-mcp.exe` in that environment's `Scripts` folder.

`flex-mcp` uses the active `flex.toml` and talks to the station on the same
PC. FLEX has to be running. Options:

| Option | Use |
|---|---|
| `--config <path>` | Another `flex.toml` |
| `--station`, `--runner`, `--token` | A station on another PC, which needs a `[server] token` |
| `--install-skill [dir]` | Copy the `flex-run` skill into a skills folder (default `~/.claude/skills`) and exit |

To try it without hardware, start the demo station and point the server at
it:

```powershell
flex serve --config examples/demo/flex.toml
```

```powershell
claude mcp add flex-demo -- flex-mcp --config examples/demo/flex.toml
```

Then ask, for example: *"Sweep the source from 0 to 3 V in 16 steps and
record the current."*

## How a request goes

1. The agent calls `station` and sees a `source` with a `voltage` parameter
   limited to ±5 V and a readable `current`.
2. It calls `guide` and writes a script with a `run(station, stop, points)`
   function that records each point and returns the output to zero in a
   `finally` block.
3. It calls `submit_run`. The run is `pending`. The agent tells the user
   what the script will do and that it is waiting for approval.
4. The user opens the Runs tab, reads the script, and approves it.
5. The run takes the lease, executes, and writes its data file and record.
6. The agent's `wait_for_run` returns `done` with the result. It reports the
   result and the experiment ID.

On the station, the agent appears in the Clients list as
"ELVIS (AI agent)", its run is marked as coming from an AI agent, and
every write the run makes appears in the Activity list like any other.

## Before using it on real instruments

- Set limits in `flex.toml` for every parameter and operation that reaches
  the sample. An agent plans inside the limits it is shown; without limits
  it has nothing to plan against.
- Set a safe state for every instrument.
- Read the script before approving. The agent's summary of what it will do
  is a convenience; the script is what runs.
