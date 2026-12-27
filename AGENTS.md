# AGENTS.md

An index for coding agents.

`expecto` is a transparent TTY wrapper CLI tool written in Python. It
relays I/O between the terminal and a child process (default:
`$SHELL`), and on a hotkey (`Ctrl-/`) takes a natural-language goal,
which an LLM pursues by typing commands and keystrokes into the
terminal. It wraps the tty itself, not a specific shell, so it also
works over ssh and on vendor CLIs.

## Documents

Read `docs/Design.md` first: it explains the terms and the architecture.
Read `docs/Development.md` before changing anything: it covers the
commands, the tests, the source map and the conventions. Read the others
when you work on the part that they describe.

| document | contents |
|:--|:--|
| `README.md` | overview, installation, usage and configuration for users |
| `docs/Design.md` | purpose, terms, architecture, a query from start to end, concurrency, session, safety, limitations, TODO |
| `docs/Terminal.md` | keys, the query line, slash commands, the captured screen, drawing on the user's terminal |
| `docs/Execution.md` | the loop between the agent and the terminal, completion detection, interrupts |
| `docs/Safeguard.md` | the rating of commands and keys by the judge, and their confirmation by the user |
| `docs/Conversation.md` | what the agent and the judge are told, the prompt cache, compaction, logs |
| `docs/Extensions.md` | MCP servers and skills |
| `docs/Config.md` | configuration files, precedence, handling of mistakes |
| `docs/Development.md` | commands, tests, source map, conventions, release |

## README.md

`README.md` is a document for users. Do not write the detailed design
or guidance for agents in it; write them in the documents under
`docs/`.
