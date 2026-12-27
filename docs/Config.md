# Configuration

`README.md` lists the settings and their defaults, and `expecto --help` lists the command-line flags. This document describes the rules behind them.

## Files

By default, all files are in one directory, `~/.expecto`, or the one given with `--config-dir`. Settings or flags can name another path for each of them except `allowed_commands.txt`.

| file | content |
|:--|:--|
| `config.toml` | settings |
| `.env` | secrets, normally `OPENAI_API_KEY` |
| `AGENTS.md` | the user's instructions to the agent |
| `skills/` | the user's skills ([Extensions.md](Extensions.md#skills)) |
| `dangerous_patterns.txt` | additional dangerous patterns ([Safeguard.md](Safeguard.md#fixed-checks)) |
| `allowed_commands.txt` | commands that the user has allowed permanently; the only file here that expecto writes on its own |

- **Secrets are separate from settings**, so that `config.toml` can be shared or kept under version control. expecto does not accept an API key in `config.toml`. The token of an MCP server can refer to an environment variable instead of containing the secret.
- **There is only one place to look.** expecto does not search the current directory for a `.env`, so it behaves the same wherever it is started.
- **Patterns have a file of their own**, because regular expressions are easy to get wrong inside the quotes of TOML.

## Precedence

Later sources override earlier ones: defaults, `config.toml`, command-line flags, slash commands. An environment variable that is already set overrides `.env`. An empty string in `config.toml` means that the setting is not set. For `judge_reasoning_effort`, it removes the default.

Some settings have no default in expecto, such as `base_url` and `reasoning_effort`. If they are not set, the OpenAI library or the backend decides. The library also reads environment variables of its own, for example `OPENAI_BASE_URL`.

Two defaults need an explanation:

- `judge_reasoning_effort` defaults to `none`, because the user waits for the judge before every command.
- `context_window` defaults to a fixed number, because backends have no common way to report the real limit. Users of a model with a smaller window have to set it. The message at the start of a session shows the value in use.

## Mistakes in the configuration

expecto refuses to start in these cases:

- **There is no API key.**
- **A file or directory given on the command line does not exist.** The user has just asked for it.
- **`config.toml` is invalid**: it is not valid TOML, or it contains an unknown section, an unknown key, or an invalid value. Going on without the setting can do harm. Without a `base_url`, for example, requests go to OpenAI, so ignoring a misspelled `base_url` would send the API key of another service to OpenAI. expecto reports all invalid settings at once.

In the other files, expecto skips what it cannot use, such as a skill without a description or an invalid pattern, and starts with a warning. An MCP server that cannot be reached is skipped in the same way ([Extensions.md](Extensions.md#mcp-servers)). A file that does not exist is normal and causes no message, even if `config.toml` names it.

Some mistakes are not handled well. expecto stops at the start with a Python error if it cannot write to `raw_io_log_file`, if it may not read `config.toml`, or if a skill, `AGENTS.md`, or `dangerous_patterns.txt` is not valid UTF-8. If it cannot write to `log_file`, every query fails. If the program named by `shell` does not exist, the session ends at once.
