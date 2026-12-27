# Development

Read [Design.md](Design.md) first for the terms and the architecture.

## Commands

| command | purpose |
|:--|:--|
| `uv sync` | install the dependencies |
| `make test` | unit tests |
| `uv run ty check` | type check |
| `make e2e-test` | end-to-end tests |

expecto needs Python 3.11 or later and uses `uv` to manage packages. `tools/keycheck.py` prints the bytes that a key press sends, which helps debug terminal-specific issues.

## Tests

The files in `tests/` correspond to the modules in `src/expecto/`. Update the tests whenever you change the code. Test the logic of expecto, not the behavior of libraries.

Test code that deals with a terminal on a real pty, not on a mock. Code that reads from the terminal must accept another file descriptor, so that a test can provide the input.

The end-to-end tests run expecto in a container against a small local model. They need `podman` and are slow, so they are separate from the unit tests.

GitHub runs tests only for a release, not for a push or a pull request. Run the unit tests and the type check before you commit.

## Source map

| part | modules |
|:--|:--|
| startup and shutdown | `cli`, `config` |
| terminal and child | `tty_controller` (the user's terminal), `pty_manager` (pty and child), `fdio` (writing) |
| relay and input | `io_relay` (event loop callbacks, the running execution), `input_router` (states, hotkey, editing), `response_filter` (replies from the terminal), `query_ui` (query line) |
| captured screen | `screen_buffer` |
| display | `style` (symbols, colors, spinner), `markdown` |
| slash commands | `slash_commands` |
| execution loop | `executor`, `keys` (notation of keys), `settle` (completion detection) |
| conversation with the agent | `llm_client` (requests, history, instructions, compaction, log) |
| safeguard | `safeguard` (confirmation, stored approvals), `judge`, `dangerous` (patterns) |
| extensions | `mcp_client`, `skills` |

Write to the terminal and the pty only through `fdio`. A single write can stop after writing only part of the data, for example when the child's input buffer is full.

## Conventions

- Write documents, code, and comments in English.
- Give every function argument and return value a type, and avoid `Any`.
- Keep comments to a minimum.
- Documents describe the design and its reasons, not what the code already shows. Do not name functions or variables in them. State each fact in one document and link to it from the others.
- Use the terms defined in `Design.md`, one name for one thing.
- Documents and comments describe the present state. History belongs in commit messages. Correct documents and comments in the same change that makes them wrong.
- Comments refer to a document by its path, and to a section by its title, as in `docs/Terminal.md, "Keys"`.

## Release

Pushing a tag `v<version>` runs the tests, publishes the package `expecto-agent` to PyPI, and creates a GitHub release with the message of the tag as its description.

1. Set the version in `pyproject.toml`, run `uv lock`, and commit both files.
2. Create the tag with `git tag -a v<version>`. Write a list of the changes for users as the message. Git drops lines that begin with `#`.
3. Push the branch and the tag.

PyPI does not accept the same version twice, so a broken release needs a new version.
