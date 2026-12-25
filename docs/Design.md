# expecto design

## 1. Purpose

expecto wraps the tty itself, not a shell, so the LLM can operate whatever the terminal connects to, including `ssh` hosts and router or switch CLIs. For the same reason, nothing may depend on PS1 or readline.

Non-goals: Windows, GUI or TUI dashboards, multiplexer features, secret management or password dialogs, and audit logging.

## 2. Operation

```
[passthrough] --(hotkey)--> [query] --(Enter)--> [executing]
      ^                        |                      |
      +-----(Esc / Ctrl-C)-----+                      |
      +-------(final answer, error, or Ctrl-C)--------+
```

passthrough relays bytes in both directions and records the screen. query collects the request, and executing runs the LLM's command-execute-observe loop (`Execution.md`). In query and executing, expecto withholds user input from the child.

The conversation continues across queries for the entire session, however an execution ends (`Conversation.md`).

## 3. Concurrency

Everything runs on one asyncio event loop without threads or locks. Making only the LLM calls asynchronous would require bridging two concurrency models.

One always-on relay moves bytes between the terminal and the child from synchronous fd callbacks, which need no extra buffering layer. Every wait (output settling, a key press, or the LLM) awaits an event, so relay logic exists only once.

An execution runs as one task that Ctrl-C cancels. Cancellation reaches every await, aborts the HTTP request in flight, and needs no interrupt flags. Because cancellation is normal control flow, expecto does not put tasks in a task group, which would tie their fates together.

expecto writes the JSONL log synchronously because entries are small and a worker thread would break the no-threads rule.

## 4. Session lifecycle

`expecto -- ssh myrouter` runs a command with arguments; `--shell` and the `shell` key take a single executable without arguments.

When the child exits, expecto cancels any running execution and exits with the child's exit status.

expecto restores terminal settings on every normal or exceptional exit, but not on SIGTERM because it installs no handler; `stty sane` or `reset` recovers the terminal.

expecto refuses nested sessions because the outer expecto would capture the hotkey. It gives the child `EXPECTO_ACTIVE=1` and does not start when `EXPECTO_ACTIVE` is set. `env -u EXPECTO_ACTIVE expecto` bypasses the check; expecto does not detect nesting across `ssh`.

## 5. Safety

The real safeguard is that the user sees every command and its output and can press Ctrl-C at any time. Sandboxing cannot reach a remote target, so the only other means is a gate before execution, which lowers risk without guaranteeing anything (`Execution.md`).

Passwords typed without echo do not appear on the screen, so they do not reach the LLM, but the `--raw-io-log-file` log records all input.

### Open issues: human oversight

- A command runs as soon as it is typed, and expecto shows the LLM's risk level and reason only for commands that need confirmation. For all other commands, the user has neither the information nor the time to stop them.
- Both the risk level and the reason come from the LLM, which terminal text can manipulate through prompt injection. Built-in patterns catch only catastrophic commands, and nothing limits a session to read-only operations.
- `send_keys` is not gated at all, although it can run any shell command.
- A command whose risk level the LLM omits counts as `read_only`, the least strict level.
- Ctrl-C stops the LLM but not a command that is already running.
- Holding back the final Enter does not always prevent execution. Each line of a multi-line command runs when its line break is typed, and in a full-screen program every key takes effect at once.
- Asking too often teaches the user to approve without reading.

### Open issues: secrets

- Screen text, queries, and MCP results go unmasked to the LLM and the `--log-file` log, including any password, key, or token in them.
- Captured text makes secrets hard to recognize: line wrapping splits long tokens, truncation can cut one in half, and an encoded secret (base64, for example) matches no known form. No masking can be complete.
- During an execution, expecto discards the user's keystrokes, so the user cannot answer a password prompt. The newline that ends the execution then submits an empty password.
- The local terminal state reveals a password prompt of a local program, but not one on the far side of `ssh`.

## 6. Accepted limitations

- expecto draws the query prompt over full-screen programs (`vim`, `less`, `top`). This affects only painted cells and Ctrl-L repaints them, so switching screens is not worth the machinery.
- expecto judges settling by silence, so a slow command can look finished.
- Key handling during IME composition is unverified.
- Each step sends the entire history, so cost grows faster than the number of steps. Compaction runs only between queries, and expecto enforces no token or cost budget.

## 7. TODO

- Resolve the open safety issues (§5). `Execution.md` §9 holds the design for `run_command`.
- Refine the system prompt.
- Add a token or cost budget per execution.
- Compact by thinning only old tool results.
- Detect command completion with shell integration (OSC 133, PS1 markers) in the user's own shell.
- Relay stdio MCP server stderr through the pump.
- Reconnect MCP servers that die mid-session.
- Support MCP resources and prompts.
- Filter MCP tools per server.
- Cap very large `SKILL.md` files.
- Support project-local skills.
- Add `--hotkey` and `--settle-ms` flags.
- Support session recording or screenshots for verification.
- Support several concurrent sessions.
