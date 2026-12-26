# Configuration

`README.md` lists the keys of `config.toml` and their defaults.

## 1. Files

```
~/.expecto/
├── .env                    # secrets, normally OPENAI_API_KEY
├── config.toml             # behavior
├── AGENTS.md               # user instructions for the system prompt
├── skills/                 # one directory per skill
├── dangerous_patterns.txt  # extra patterns for the safeguard
└── allowed_commands.txt    # commands allowed permanently
```

expecto keeps secrets and behavior apart, so it warns about and ignores an API key in `config.toml`. The only file it writes here is `allowed_commands.txt` (`Safeguard.md`).

`--config-dir` moves the entire directory. expecto provides no environment variable for it and ignores `XDG_CONFIG_HOME`, so there is only one place to look.

expecto does not search for `.env` in the current directory, so it behaves the same wherever it starts. Variables already set take precedence over `.env`. `config.toml` cannot name another `.env` because expecto loads `.env` first.

`dangerous_patterns.txt` is separate because regexes are error-prone inside TOML strings. It holds one case-insensitive regex per line, and `#` starts a comment line.

## 2. Precedence

Precedence is built-in defaults < `config.toml` < CLI flags < slash commands (`Terminal.md`). An empty string means unset. When `base_url` or `reasoning_effort` is unset, expecto omits it from the request so the SDK or API default applies.

`judge_reasoning_effort` defaults to `none` instead of unset, because the user waits for the review of every command. An empty string omits it from the request, for a model that rejects the parameter or that value.

## 3. Environment variables

| variable | use |
|:--|:--|
| `OPENAI_API_KEY` | required |
| `SHELL` | default child command |
| `EXPECTO_ACTIVE` | marks a session to refuse nesting (`Design.md`) |
| `$NAME` in an MCP `token` | holds the token (`MCP.md`) |
| `OPENAI_BASE_URL` | read by the OpenAI SDK, used when neither `--base-url` nor `base_url` is set |
| `OPENAI_ORG_ID`, `OPENAI_PROJECT_ID`, and others | read by the OpenAI SDK |

## 4. Errors

Because expecto is a terminal wrapper, running with safe defaults and a warning is better than not starting over a typo. expecto therefore warns about and ignores an unknown key or section, or an invalid value.

expecto refuses to start when `OPENAI_API_KEY` is missing or a path given with `--config-dir`, `--config`, `--env`, `--agents-md`, or `--dangerous-patterns-file` does not exist.

expecto also refuses to start when `config.toml` is not valid TOML or has a key outside a section. If it ignored the file or the key, and with it a `base_url`, it would send the API key of another service to OpenAI.

expecto silently ignores any other missing configuration file or directory. This includes a path set in `config.toml`, so a mistyped `dangerous_patterns_file` there leaves only the built-in patterns in effect.

## 5. Context window

expecto reads `context_window` from configuration instead of discovering it. OpenAI-compatible APIs have no common way to report it, and probing the endpoints of each backend (llama.cpp, vLLM, ollama, LM Studio) would send requests bound to fail at every start. Without it, expecto assumes 128000, the most common size among current models. The session start line shows the value and whether it comes from the config or the default.
