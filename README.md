

# expecto 👻 — A Terminal Agent that Accompanies You

[![PyPI](https://img.shields.io/pypi/v/expecto-agent)](https://pypi.org/project/expecto-agent/)

An AI agent summoned by `expecto` accompanies you in your terminal;
the agent watches what you do there and, when you ask, sends
keystrokes on your behalf.

In contrast to *coding agents*, which operate the computer while you
just watch their output, an *accompanying terminal agent* keeps the
terminal as the interface between you and the computer, where you and
the agent collaborate.

https://github.com/user-attachments/assets/923a9fda-c743-4dfb-a812-ad08a0391574

<div align="center">

*Demo: a user works in the terminal as usual, and the agent watches
and starts sending keystrokes when queried (`?` indicates query mode).*

</div>


## How to use

### Install

* `pip install expecto-agent`
* `uv tool install expecto-agent`

Install from source:

* `pip install git+https://github.com/upa/expecto`
* `uv tool install git+https://github.com/upa/expecto`


### Run `expecto` in Your Terminal

```console
# Set API Key
export OPENAI_API_KEY="[API KEY HERE]"

# Execute the expecto command
expecto
```

Press `Ctrl-/` (the default hotkey) to query your AI agent.


#### With Other LLM Backends

`-u` overrides the endpoint URL, and `-m` overrides the model. For example:
```console
export OPENAI_API_KEY=ollama
expecto -u http://localhost:11434/v1 -m gpt-oss:20b
```

See [Configuration](#configuration) for all available options.


## Architecture

`expecto` is implemented as a transparent `pty` wrapper, so it
captures all terminal I/O below it. This is what makes it
shell-agnostic. Also, `expecto` can control remote machines over e.g.,
SSH, telnet, and serial cables: not only Linux machines but also
anything with a CLI, such as network devices.

`expecto` keeps a single LLM conversation for the whole pty session:
the conversation lasts from when you launch `expecto` until you exit.
When you send a query, the terminal output produced since the previous
query is sent along with it, so the agent also knows what you did by
hand in between.


## Command Approval

An LLM may try to run potentially dangerous commands and
keystrokes. As in the auto mode of Claude Code, another LLM judges the
risk of those inputs by the agent, and `expecto` asks for your
approval depending on the result.

```
┌───────────────────────────────┐
│ » sudo systemctl restart sshd │
└───────────────────────────────┘
▲ Risk: mutating - restarts sshd; new connections fail for a moment

Approve? [Y/n/space] (space: pause). Runs in 10s
```

`readonly` commands run without approval. `mutating` commands, which
change something, run after 10 seconds unless you stop them. `unknown`
and `destructive` commands, whose effects cannot be determined or are
hard to undo, do not run until you approve them.

You can stop the agent by pressing `Ctrl-C` at any time.


## Commands

A query that starts with `/` is a command to `expecto` itself:

| Command                                      | Description                                                                     |
|:---------------------------------------------|:--------------------------------------------------------------------------------|
| `/model [name]`                              | Show or change the model.                                                       |
| `/effort [level]`                            | Show or change the reasoning effort.                                            |
| `/usage`                                     | Show the tokens used in this session.                                           |
| `/context`                                   | Show how full the context window is.                                            |
| `/compact`                                   | Summarize the conversation to free space in the context window.                 |
| `/clear`                                     | Make the agent forget the conversation and start a new one.                     |
| `/dump agent [path]`<br>`/dump judge [path]` | Dump the context of the agent, or of the LLM that judges risks, to a JSON file. |
| `/mcps`                                      | List the MCP tools and the servers that failed to connect.                      |
| `/skills`                                    | List the skills.                                                                |
| `/help`                                      | List the commands.                                                              |



## Configuration

`expecto` reads `~/.expecto/config.toml`. All keys are optional;
command-line flags override the file.

`OPENAI_API_KEY` is intentionally *not* read from this file — set it
in the environment or in `~/.expecto/.env`.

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

[color]                         # ANSI terminal colors and #rrggbb
text = "bright-black"           # the agent's answers, the commands it types, and other text from expecto
query = "blue"                  # your query
slash_command = "cyan"          # a command such as /model
code = "cyan"                   # `code` in the agent's answers
action = "yellow"               # » what the agent is about to do
notice = "green"                # the ● in notices and results (the rest uses the "text" color)
problem = "red"                 # ! warnings and errors
risk = "red"                    # the ▲ in "▲ Risk: ..."
mutating = "yellow"             # the risk level that follows
unknown = "magenta"
destructive = "red"

[agent]
agents_md_file = ""             # your instructions to the agent (empty: ~/.expecto/AGENTS.md)
skills_dir = ""                 # directory of your skills (empty: ~/.expecto/skills)
type_interval_ms = 10           # delay between the keys the agent types (0: key by key without delay, -1: all at once)
settle_ms = 500                 # check whether a command has finished after this long without output
settle_timeout_ms = 30000       # stop waiting for a command after this long; the agent decides whether to wait longer

[context]
compact_thresh_percent = 75     # summarize the conversation when it fills this % of context_window
new_output_max_chars = 20000    # max characters of recent terminal output sent along with a query
tool_output_max_percent = 4     # max size of one command's output sent to the LLM, as % of context_window

[command_approval]
confirm_level = "unknown"       # ask before running commands of this risk or higher: mutating/unknown/destructive (never: no judging, no asking about commands)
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

`type` is `stdio`, `sse`, or `streamable-http`. MCP tools appear to the
agent as `mcp__<server>__<tool>`, and every call is printed on your
screen as it happens. A server that fails to connect is reported and
skipped — `expecto` still starts.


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

Only the `description` goes into the agent's system prompt. When a
goal matches it, the agent calls `load_skill` and reads the rest, so a
long procedure costs you nothing until it is relevant. Write the
description to say both what the skill covers and when to use it.

An MCP server can provide skills too, if it supports
[Skills over MCP](https://modelcontextprotocol.io/extensions/skills/overview).
They are named `mcp:<server>:<skill>`. Because someone else wrote them,
`expecto` asks before the agent loads one. Press `v` to read the whole
skill first.
