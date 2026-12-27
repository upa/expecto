# AGENTS.md

An index for coding agents.

`expecto` is a transparent TTY wrapper CLI tool written in Python. It
relays I/O between the terminal and a child process (default:
`$SHELL`), and on a hotkey (`Ctrl-/`) takes a natural-language goal,
which an LLM pursues by typing commands and keystrokes into the
terminal. It wraps the tty itself, not a specific shell, so it also
works over ssh and on vendor CLIs.

## Documents

Read `docs/Development.md` before changing anything. It covers the
build, the tests, the type check, the source map and the conventions.

| document | contents |
|:--|:--|
| `README.md` | overview, installation, usage and configuration for users |
| `docs/Development.md` | commands, tests, source map, conventions, release |
| `docs/Design.md` | purpose, operation, concurrency, session lifecycle, safety and its open issues, limitations, TODO; start here for the design |
| `docs/Terminal.md` | the hotkey, terminal responses, the query line, screen capture, display, slash commands |
| `docs/Execution.md` | the execution loop, terminal tools, completion detection, interrupts, system prompt |
| `docs/Safeguard.md` | the review and the confirmation of commands and keys before they are typed |
| `docs/Conversation.md` | the message history, prompt cache, compaction |
| `docs/Config.md` | configuration files, precedence, environment variables, errors |
| `docs/MCP.md` | the MCP client |
| `docs/Skills.md` | Agent Skills |

## README.md

`README.md` is a document for users. Do not write the detailed design
or guidance for agents in it; write them in the documents under
`docs/`.
