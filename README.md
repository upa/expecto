

# expecto 👻 — Summon an AI agent into your terminal

An AI agent summoned by `expecto` silently follows everything on your
terminal, and when you ask the AI agent, it runs commands on your
behalf until the goal is done.






https://github.com/user-attachments/assets/923a9fda-c743-4dfb-a812-ad08a0391574







## How to use

* Install

```console
uv tool install git+https://github.com/upa/expecto
```

* Set an API key and run

```console
export OPENAI_API_KEY="[API KEY HERE]"

# Execute the `expecto` command
expecto
```

Press `Ctrl-/` (the default hotkey) to query your AI agent.

`-u` / `--base-url` overrides the endpoint, and `-m` / `--model`
overrides the model. For example:

```console
OPENAI_API_KEY=ollama expecto -u http://localhost:11434/v1 -m gpt-oss:20b
```

With a local LLM, set `context_window` in the config file to the
context length the server actually runs with (e.g. ollama's `num_ctx`
or llama-server's `--ctx-size`). expecto cannot ask the backend, so it
otherwise assumes 128000 tokens, which is often far more than a local
server provides.

A query that starts with `/` is a command to `expecto` itself:

* `/model [name]` shows or changes the model.
* `/effort [level]` shows or changes the reasoning effort.
* `/usage` shows the tokens used in this session.
* `/context` shows how full the context window is.
* `/compact` summarizes the conversation to free space in the context
  window.
* `/clear` makes the agent forget the conversation and start a new one.
  The token counts shown by `/usage` stay.
* `/mcps` lists the MCP tools and the servers that failed to connect.
* `/skills` lists the skills.
* `/help` lists the commands.

Changes last until you exit `expecto`. To begin a query to the agent with
a path such as `/var/log`, put a space before it.

See [Configuration](#configuration) for all available options.


## Architecture

`expecto` is implemented as a transparent `pty` wrapper, so it
captures all terminal I/O below it. This is what makes it
shell-agnostic. Also, `expecto` can control remote machines through
SSH. Remote machines are not only Linux machines but also anything
with a CLI, such as network devices.

`expecto` keeps a single LLM conversation for the whole pty session:
the context window lasts from launching `expecto` until you exit.
When you send a query, the terminal output produced since the previous
query is sent along with it (the amount is capped, configurable via
`new_output_max_chars`), so the agent also knows what you did by hand
in between. When the conversation grows past a threshold
(`compact_thresh_percent` of `context_window`), it is compacted: summarized so the session can
keep going without exhausting the context window.



## Configuration

`expecto` keeps its files in `~/.expecto/`. `--config-dir PATH` points
all of them at another directory.

`expecto` reads `~/.expecto/config.toml` (or a file given by
`--config`). All keys are optional; command-line flags override the
file. `OPENAI_API_KEY` is intentionally *not* read from this file —
set it in the environment or in `~/.expecto/.env` (or the file
given by `--env`).

```toml
[llm]
model = "gpt-5.4"               # the LLM to use
base_url = ""                   # URL of an OpenAI-compatible API (empty: OpenAI)
reasoning_effort = ""           # none/minimal/low/medium/high/xhigh/max (empty: the model's default)
context_window = 128000         # context length of the model, in tokens

[terminal]
shell = ""                      # program to start in the terminal (empty: $SHELL)
hotkey = "ctrl-/"               # key that opens the query prompt, "ctrl-<char>"
scrollback_lines = 5000         # lines of terminal output kept for the agent

[color]                         # see below for the values
text = "bright-black"           # the agent's answers, the commands it types, and other text from expecto
query = "blue"                  # your query
slash_command = "cyan"          # a command such as /model
code = "cyan"                   # `code` in the agent's answers
action = "yellow"               # ▸ what the agent is about to do
notice = "green"                # the ● in notices and results (the rest uses the "text" color)
problem = "red"                 # ! risks, warnings and errors

[agent]
agents_md_file = ""             # your instructions to the agent (empty: ~/.expecto/AGENTS.md)
skills_dir = ""                 # directory of your skills (empty: ~/.expecto/skills)
type_interval_ms = 10           # delay between the keys the agent types (0: key by key without delay, -1: all at once)
settle_ms = 500                 # a command counts as finished after this long without output
settle_timeout_ms = 30000       # the agent stops waiting for a command that is still printing after this long

[context]
compact_thresh_percent = 75     # summarize the conversation when it fills this % of context_window
new_output_max_chars = 20000    # max characters of recent terminal output sent along with a query
tool_output_max_percent = 4     # max size of one command's output sent to the LLM, as % of context_window

[command_approval]
confirm_level = "unknown"       # ask before commands of this risk or higher: mutating/unknown/destructive (never: no judging, no asking about commands)
confirm_delay_ms = 10000        # time you have to stop the other commands before they run (readonly ones run at once)
judge_model = ""                # the LLM that judges the risk of commands (empty: same as model)
judge_reasoning_effort = "none" # same values as reasoning_effort (empty: the model's default)
judge_timeout_ms = 10000        # ask for your approval if judging takes longer than this
dangerous_patterns_file = ""    # extra regexes for commands always treated as destructive (empty: ~/.expecto/dangerous_patterns.txt)

[log]
log_file = ""                   # save queries, LLM requests and responses to this file as JSONL (empty: off)
raw_io_log_file = ""            # save everything you type, including passwords, to this file for debugging (empty: off)

[mcp]
connect_timeout_ms = 10000      # skip an MCP server that does not connect within this time
```

A color is `black`, `red`, `green`, `yellow`, `blue`, `magenta`, `cyan`,
`white`, or one of these prefixed with `bright-`, such as `bright-red`. The theme
of your terminal decides how these look. For an exact color, use
`#rrggbb`.


## Command Approval

An LLM may try to run potentially dangerous commands. Like the auto mode
of Claude Code, `expecto` has another LLM judge the risk of the commands
that the agent is about to run, and asks for your approval depending on
the result. `readonly` commands run automatically. `mutating` commands,
which change something, run after 10 seconds unless you stop them.
`unknown` commands, whose effect cannot be determined, and `destructive`
commands, which are hard to undo, do not run until you approve them.

```
▸ sudo systemctl restart sshd
▸ systemctl status sshd --no-pager
! Risk: mutating - restarts sshd; new connections fail for a moment

Approve? [Y/n/space] (space: pause). Runs in 10s
```

The judgment can be wrong, and it does not cover MCP tools or the keys
that the agent sends to interactive programs. Press `Ctrl-C` to stop the
agent at any time.


## Skills

A skill is a procedure you write once for a recurring kind of task. Put
each one in `~/.expecto/skills/<name>/SKILL.md`, for example:

```markdown
---
name: junos-upgrade
description: Upgrade Junos on our edge routers. Use when asked to upgrade or reboot rtr1-rtr4.
---

# Junos upgrade

1. `request system snapshot` before anything else.
2. ...
```

Only the `description` goes into the agent's system prompt; when a
goal matches it, the agent calls `load_skill` and reads the rest; a
long procedure costs you nothing until it is relevant. Write the
description to say both what the skill covers and when to use it.

An MCP server can provide skills too, if it supports
[Skills over MCP](https://modelcontextprotocol.io/extensions/skills/overview).
They are named `mcp:<server>:<skill>`. Because someone else wrote them,
`expecto` asks before the agent loads one. Press `v` to read the whole
skill first.



## MCP servers

Declare MCP servers as `[mcp.<name>]` tables in `config.toml`, and
`expecto` connects to them at startup and offers their tools to the agent
alongside the terminal:

```toml
[mcp.docs]
type = "stdio"
command = "npx"
args = ["-y", "@example/docs-mcp"]

[mcp.inventory]
type = "streamable-http"
url = "http://localhost:9001/mcp"
token = "$INVENTORY_TOKEN"       # "$NAME" reads the environment variable
```

`type` is `stdio`, `sse`, or `streamable-http`. Their tools appear to the
agent as `mcp__<server>__<tool>`, and every call is printed on your
screen as it happens. A server that fails to connect is reported and
skipped — expecto still starts.


