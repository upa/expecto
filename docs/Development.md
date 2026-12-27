# Development

## 1. Commands

| command | purpose |
|:--|:--|
| `uv sync` | install the dependencies |
| `uv run pytest tests/ -v` or `make test` | unit tests |
| `uv run pytest tests/test_foo.py::TestClass::test_name -v` | a single test |
| `uv run ty check` or `uv run ty check src/<path>` | type check |
| `make e2e-test` | end-to-end tests |

The package manager is `uv`. `tools/keycheck.py` prints the bytes a key press sends.

## 2. Tests

`tests/` mirrors `src/expecto/`. Update the tests with every code change. Test expecto's logic, not the behavior of the standard library or other libraries.

Test tty and pty code with a real pseudo-terminal pair. Components that read stdin must accept another file descriptor so tests can feed them input.

End-to-end tests run a real expecto against llama.cpp's `llama-server` with a small model in a container. They need only `podman` and are slow, so run them separately. To use another model, build the image with `podman build --build-arg MODEL_URL=...`; the `make` target always uses the default.

## 3. Source map

| module | contents | document |
|:--|:--|:--|
| `cli` | entry point, arguments, session setup and shutdown | `Design.md` |
| `tty_controller` | raw mode, window size | `Design.md` |
| `pty_manager` | pty, child process | `Design.md` |
| `io_relay` | relay, execution task, waiting for keys | `Design.md` |
| `fdio` | the fd-write helper that every write goes through | |
| `input_router` | state machine, hotkey, query-line editing | `Terminal.md` |
| `response_filter` | terminal responses in the input | `Terminal.md` |
| `query_ui` | query prompt | `Terminal.md` |
| `slash_commands` | commands to expecto itself, such as `/model` | `Terminal.md` |
| `screen_buffer` | screen capture, new output, shell state | `Terminal.md`, `Execution.md` |
| `style` | symbols and colors of expecto's own text, spinner | `Terminal.md` |
| `markdown` | Markdown in the final answer | `Terminal.md` |
| `executor` | execution loop | `Execution.md` |
| `keys` | key notation of `send_keys` | `Execution.md` |
| `settle` | waiting for a command to finish | `Execution.md` |
| `safeguard` | confirmation of commands, keys, and skills from MCP servers, stored approvals | `Safeguard.md`, `Skills.md` |
| `judge` | the LLM conversation that reviews commands and keys | `Safeguard.md` |
| `dangerous` | dangerous-command patterns | `Safeguard.md` |
| `llm_client` | LLM requests, history, compaction, system prompt, JSONL log | `Conversation.md`, `Execution.md` |
| `config` | `config.toml` | `Config.md` |
| `mcp_client` | MCP servers, their tools and skills | `MCP.md`, `Skills.md` |
| `skills` | skills | `Skills.md` |

## 4. Conventions

- Write documents, code, and comments in English.
- Type all code, avoid `Any`, and run `uv run ty check` before completing a change.
- Limit documents to design, intent, and procedures that the code does not show. Do not name functions or variables. State each fact in one document and refer to it from the others.
- Describe the present state in documents and comments; put history in commit messages. Fix documents and comments in the same change that makes them inaccurate. Keep comments to a minimum.

## 5. Release

Pushing a tag `v<version>` publishes expecto to PyPI as `expecto-agent` and then creates a GitHub Release whose description is the tag message.

1. Set the version in `pyproject.toml`, run `uv lock`, and commit both files.
2. Create the tag with `git tag -a v<version>`. Write the changes for users as a list; Git drops lines that start with `#`.
3. Push the branch and the tag.

PyPI never accepts the same version twice, so fix a broken release with a new version.
