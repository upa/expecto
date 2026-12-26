# expecto design

## 1. Purpose

expecto wraps the tty itself, not a shell, so the LLM can operate whatever the terminal connects to, including `ssh` hosts and router or switch CLIs. For the same reason, nothing may depend on a particular shell, its prompt, or readline.

Non-goals: Windows, GUI or TUI dashboards, multiplexer features, secret management or password dialogs, and audit logging.

## 2. Operation

```
[passthrough] --(hotkey)--> [query] --(Enter)--> [executing]
      ^                        |                      |
      +-----(Esc / Ctrl-C)-----+                      |
      +-------(final answer, error, or Ctrl-C)--------+
```

passthrough relays bytes in both directions and records the screen. query collects the request, and executing runs the LLM's command-execute-observe loop (`Execution.md`) or a slash command (`Terminal.md`). In query and executing, expecto withholds user input from the child.

The conversation continues across queries, however an execution ends, until the session ends or the user clears it (`Conversation.md`).

## 3. Concurrency

Everything runs on one asyncio event loop without threads or locks. Making only the LLM calls asynchronous would require bridging two concurrency models.

One relay moves bytes between the terminal and the child, in callbacks that run when a file descriptor becomes readable. Every wait (for a command, a key press, or the LLM) awaits an event instead of blocking, so no wait needs a relay loop of its own.

An execution runs as one task that Ctrl-C cancels. Cancellation reaches every await, aborts the HTTP request in flight, and needs no interrupt flags. expecto does not use task groups, where the failure of one task cancels the others.

expecto writes the `--log-file` log (JSONL) synchronously because entries are small and a worker thread would break the no-threads rule.

## 4. Session lifecycle

`expecto -- ssh myrouter` runs a command with arguments; `--shell` and the `shell` key take a single executable without arguments.

When the child exits, expecto cancels any running execution and exits with the child's exit status.

expecto restores terminal settings on every normal or exceptional exit, but not on SIGTERM because it installs no handler; `stty sane` or `reset` recovers the terminal.

expecto refuses nested sessions because the outer expecto would capture the hotkey. It gives the child `EXPECTO_ACTIVE=1` and does not start when `EXPECTO_ACTIVE` is set. `env -u EXPECTO_ACTIVE expecto` bypasses the check; expecto does not detect nesting across `ssh`.

## 5. Safety

The real safeguard is that the user sees every command and its output and can press Ctrl-C at any time. Sandboxing cannot reach a remote target, so the only other means is a review before execution, which lowers risk without guaranteeing anything (`Safeguard.md`).

Passwords typed without echo do not appear on the screen, so they do not reach the LLM, but the `--raw-io-log-file` log records all input.

### Open issues: human oversight

- `send_keys` is not reviewed at all, although it can run any shell command. Holding back Enter would not be enough: in a full-screen program every key takes effect at once.
- The review of `run_command` depends on an LLM, and text on the terminal can still influence which commands the agent chooses. Nothing limits a session to read-only operations.
- Asking too often teaches the user to approve without reading.

### Open issues: secrets

- Screen text, queries, and MCP results go unmasked to the LLM and the `--log-file` log, including any password, key, or token in them.
- Captured text makes secrets hard to recognize: line wrapping splits long tokens, truncation can cut one in half, and an encoded secret (base64, for example) matches no known form. No masking can be complete.
- During an execution, the user's keystrokes never reach the child, so the user cannot answer a password prompt. The newline that ends the execution then submits an empty password.
- Disabled echo on the local pty reveals a password prompt of a local program, but not one on the far side of `ssh`.

## 6. Accepted limitations

- expecto draws the query prompt over full-screen programs (`vim`, `less`, `top`). Ctrl-L makes the program repaint the overwritten cells, so drawing the prompt on a separate screen is not worth the complexity.
- On a network device or an old shell, a command that is still running can look finished (`Execution.md` §4).
- Key handling during IME composition is unverified.
- Each step sends the entire history, so cost grows faster than the number of steps. Compaction runs only between queries, and expecto enforces no token or cost budget.

## 7. TODO

- Resolve the open safety issues (§5).
- Refine the system prompt.
- Add a token or cost budget per execution.
- Compact by shortening only old tool results.
- Use shell integration (OSC 133), where the shell offers it, to detect command completion.
- Pass the stderr of stdio MCP servers through the relay.
- Reconnect MCP servers that die mid-session.
- Support MCP resources and prompts.
- Filter MCP tools per server.
- Cap very large `SKILL.md` files.
- Support project-local skills.
- Add `--hotkey` and `--settle-ms` flags.
- Support session recording or screenshots for verification.
- Support several concurrent sessions.
