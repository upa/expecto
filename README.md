

# expecto 👻 — Summon an AI agent into your terminal

An AI agent summoned by `expecto` silently follows everything on your
terminal, and when you ask the AI agent, it runs commands on your
behalf until the goal is done.




https://github.com/user-attachments/assets/9aad54ca-fd0c-4379-b573-2253a691fdf2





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

With a local LLM, set `model_context_window` in the config file to the
context length the server actually runs with (e.g. ollama's `num_ctx`
or llama-server's `--ctx-size`). expecto cannot ask the backend, so it
otherwise assumes 128000 tokens, which is often far more than a local
server provides.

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
(`compact_thresh_percent` of `model_context_window`), it is compacted: summarized so the session can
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
# LLM connection
model = "gpt-5.4"               # model name
base_url = ""                   # API endpoint (default: OpenAI)
reasoning_effort = ""           # none/minimal/low/medium/high/xhigh/max
judge_model = ""                # model that reviews commands before they run (default: same as model)
judge_reasoning_effort = "none" # same choices as reasoning_effort ("" = leave it to the model)
judge_timeout_ms = 10000        # ask for your approval if a review takes longer than this

# Behavior
shell = ""                      # child command (default: $SHELL)
hotkey = "ctrl-/"               # hotkey to enter query mode, "ctrl-<char>"
color = ""                      # color of expecto's own text, "#rrggbb" (default: the terminal's gray)
query_color = ""                # color of the query prompt and its input, "#rrggbb" (default: same as color)
confirm_level = "unknown"       # lowest risk level that needs your approval: mutating/unknown/destructive, or never
confirm_delay_ms = 10000        # how long other commands that change something are shown before they run
settle_ms = 500                 # idle time to regard command output as settled
threshold_ms = 30000            # report unsettled output to the LLM after this long
llm_input_char_interval = 10    # ms between the keys the LLM types (0 = no wait, negative = all at once)

# Context for the LLM
model_context_window = 128000   # the model's context length in tokens (default: 128000)
compact_thresh_percent = 75     # compact the conversation at this % of model_context_window
scrollback_lines = 5000         # scrollback buffer capacity
new_output_max_chars = 20000    # max chars of between-query output sent to the LLM
tool_output_max_percent = 4     # max size of one command/MCP result, as % of model_context_window

# Files
log_file = ""                   # JSONL log of queries and LLM requests/responses
raw_io_log_file = ""            # raw terminal I/O log (for debugging)
dangerous_patterns_file = ""    # extra dangerous-command regex file
agents_md_file = ""             # AGENTS.md (default: ~/.expecto/AGENTS.md)
skills_dir = ""                 # skills (default: ~/.expecto/skills)

# MCP
mcp_connect_timeout_ms = 10000  # per-server connection timeout
```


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


