# MCP client

MCP servers give the LLM information the terminal cannot provide, such as an issue tracker or an inventory database. Their tools join the same loop as the terminal tools (`Execution.md`). Servers can also provide skills (`Skills.md`).

## 1. Configuration

Each `[mcp.<name>]` table defines a server (`README.md` has examples) and requires `type`:

- `stdio` takes `command` (required), `args`, and `env`.
- `sse` and `streamable-http` take `url` (required) and `token`, which expecto sends as a bearer token.

When `token` has the form `$NAME` or `${NAME}`, expecto reads it from the environment to keep the secret out of `config.toml`.

expecto warns and drops a server with an unknown `type`, a missing required key, or an unset token variable without affecting other servers. When `args`, `env`, or `token` has the wrong type, expecto warns, ignores that key, and uses the server without it.

## 2. Connection

expecto connects before starting the child and switching the terminal to raw mode. The lists of tools and skills must be fixed before the first LLM request, because they are part of the cached prompt (`Conversation.md`). The cost is that each slow server delays the shell by at most `connect_timeout_ms`.

expecto warns about and drops a server that fails to connect, so a side service cannot keep the user from getting a shell. If only listing the skills fails, expecto warns and still uses the tools. The warnings soon scroll away, so `/mcps` lists the tools and the reason why a server failed.

Connections stay open for the entire session. The task that runs the session holds them, because the MCP SDK requires the task that opened them to close them.

A stdio server does not inherit expecto's environment, which holds `OPENAI_API_KEY`; it receives the SDK's minimal environment plus its own `env`. Its stderr goes straight to the user's terminal, so its diagnostics are not lost. It bypasses the relay, however, so it can disturb the screen and the LLM does not see it.

## 3. Exposing tools

expecto names each tool `mcp__<server>__<tool>`, so identical names on different servers coexist and the log shows each call's origin.

expecto passes MCP schemas through without strict mode, unlike its own tool schemas. Most MCP schemas do not meet strict mode's requirements, and the server validates its arguments anyway.

Every tool costs prompt tokens on every request.

## 4. Calling a tool

expecto shows each call as `▸ mcp: <server>.<tool>`. The call produces no terminal output, so there is no command to wait for.

expecto returns a failure to the LLM as text starting with `Error: `. It replaces non-text content with a placeholder naming its type, such as `[non-text content omitted: image]`.
