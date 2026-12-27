from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field, fields, replace
from typing import Literal, TypeVar, cast, get_args

from expecto.style import Colors, parse_color

T = TypeVar("T")

ReasoningEffortLevel = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]

ConfirmLevel = Literal["mutating", "unknown", "destructive", "never"]

MCPServerType = Literal["stdio", "sse", "streamable-http"]

REASONING_EFFORT_LEVELS: tuple[str, ...] = get_args(ReasoningEffortLevel)
CONFIRM_LEVELS: tuple[str, ...] = get_args(ConfirmLevel)
MCP_SERVER_TYPES: tuple[str, ...] = get_args(MCPServerType)

DEFAULT_MODEL = "gpt-5.4"
DEFAULT_HOTKEY = 0x1F  # Ctrl-/
# Assumed when context_window is not set (docs/Config.md, "Precedence").
DEFAULT_CONTEXT_WINDOW = 128_000
# The rough characters-per-token ratio used wherever a token count is
# estimated from text (no tokenizer is available for an arbitrary backend).
CHARS_PER_TOKEN = 4


def config_path(name: str, config_dir: str | None = None) -> str:
    """The path of a file in the expecto config directory: the --config-dir
    path when given, otherwise ~/.expecto."""
    return os.path.join(os.path.expanduser(config_dir or "~/.expecto"), name)


_RESERVED_HOTKEYS: dict[int, str] = {
    0x03: "Ctrl-C",
    0x0D: "Enter",
    0x1B: "Esc",
}


def parse_hotkey(spec: str) -> int:
    """Parse a "ctrl-<char>" hotkey spec into its control byte.

    Raises ValueError for malformed specs and for keys that collide with
    expecto's own controls (Ctrl-C / Enter / Esc)."""
    text = spec.strip().lower()
    prefix, _, char = text.partition("-")
    if prefix != "ctrl" or len(char) != 1:
        raise ValueError(f'invalid hotkey {spec!r}: expected "ctrl-<char>"')
    if "a" <= char <= "z" or char in "@\\]^_":
        code = ord(char) & 0x1F
    elif char == "/":
        code = DEFAULT_HOTKEY
    else:
        raise ValueError(f"invalid hotkey {spec!r}: unsupported key {char!r}")
    reserved = _RESERVED_HOTKEYS.get(code)
    if reserved is not None:
        raise ValueError(f"invalid hotkey {spec!r}: conflicts with {reserved}")
    return code


class ConfigError(Exception):
    """A config file that expecto refuses to start with."""


class _Table:
    """A TOML table consumed key by key; leftovers are unknown keys.

    Bad values are never fatal: they produce a warning and are ignored."""

    def __init__(
        self, data: dict[str, object], path: str, warnings: list[str],
    ) -> None:
        self._data = dict(data)
        self._path = path
        self._warnings = warnings

    def warn(self, key: str, message: str) -> None:
        self._warnings.append(f"{self._path}: {key}: {message}")

    def take(
        self,
        key: str,
        expected: str,
        valid: Callable[[object], bool],
        instead: str = "using the default",
    ) -> object | None:
        """Consume a key. None when absent or not valid (warned)."""
        value = self._data.pop(key, None)
        if value is None or valid(value):
            return value
        self.warn(key, f"expected {expected}, got {value!r}; {instead}")
        return None

    def take_str(self, key: str) -> str | None:
        """Consume a string key. "" means unset."""
        value = self.take(key, "a string", lambda v: isinstance(v, str))
        return cast("str | None", value) or None

    def take_parsed(self, key: str, parse: Callable[[str], T]) -> T | None:
        """Consume a string key that parse turns into the value to use, or
        raises ValueError for."""
        value = self.take_str(key)
        if value is None:
            return None
        try:
            return parse(value)
        except ValueError as exc:
            self.warn(key, f"{exc}; using the default")
            return None

    def take_int(
        self, key: str, minimum: int = 1, maximum: int | None = None,
    ) -> int | None:
        if maximum is not None:
            expected = f"an integer from {minimum} to {maximum}"
        elif minimum == 1:
            expected = "a positive integer"
        else:
            expected = f"an integer >= {minimum}"
        value = self.take(key, expected, lambda v: (
            isinstance(v, int) and not isinstance(v, bool)
            and v >= minimum and (maximum is None or v <= maximum)
        ))
        return cast("int | None", value)

    def take_float(self, key: str) -> float | None:
        """Consume a number key (an integer is accepted as a float)."""
        value = self.take(
            key, "a number",
            lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        )
        return None if value is None else float(cast("float", value))

    def take_section(self, name: str) -> _Table:
        """Consume a section; an absent one is empty."""
        data = self._data.pop(name, {})
        assert isinstance(data, dict)  # checked by _apply_toml
        return _Table(
            cast("dict[str, object]", data), f"{self._path}: {name}", self._warnings,
        )

    def reject_api_key(self) -> None:
        if self._data.pop("api_key", None) is not None:
            self.warn(
                "api_key",
                "API keys are not read from the config file; "
                "set OPENAI_API_KEY in the environment (ignored)",
            )

    def take_rest(self) -> dict[str, object]:
        """Consume everything that is left."""
        rest, self._data = self._data, {}
        return rest

    def warn_unknown(self, kind: str = "key") -> None:
        for key in self._data:
            self.warn(key, f"unknown {kind} (ignored)")


def _choice(choices: tuple[str, ...]) -> Callable[[str], str]:
    def parse(value: str) -> str:
        if value not in choices:
            raise ValueError(f"must be one of {', '.join(choices)}, got {value!r}")
        return value
    return parse


@dataclass
class MCPServerConfig:
    """One MCP server from a [mcp.<name>] table (see docs/Extensions.md)."""

    name: str
    type: MCPServerType
    command: str = ""                                        # stdio
    args: list[str] = field(default_factory=list)            # stdio
    env: dict[str, str] = field(default_factory=dict)        # stdio
    url: str = ""                                            # sse / streamable-http
    token: str = ""                                          # sse / streamable-http


# A token of this form is read from the environment, which keeps the secret
# out of config.toml.
_ENV_REF = re.compile(r"\A\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?\Z")


def _parse_mcp_server(
    name: str, raw: object, prefix: str, warnings: list[str],
) -> MCPServerConfig:
    """Raises ValueError when the server cannot be used."""
    if not isinstance(raw, dict):
        raise ValueError(f"expected a table, got {raw!r}")
    table = _Table(cast("dict[str, object]", raw), prefix, warnings)
    type_ = table.take_parsed("type", _choice(MCP_SERVER_TYPES))
    if type_ is None:
        raise ValueError(f"type must be one of {', '.join(MCP_SERVER_TYPES)}")

    server = MCPServerConfig(name=name, type=cast("MCPServerType", type_))
    if type_ == "stdio":
        command = table.take_str("command")
        if command is None:
            raise ValueError("command is required for stdio")
        server.command = command
        args = table.take("args", "a list of strings", lambda v: (
            isinstance(v, list) and all(isinstance(item, str) for item in v)
        ), "ignored")
        env = table.take("env", "a table of strings", lambda v: (
            isinstance(v, dict) and all(isinstance(item, str) for item in v.values())
        ), "ignored")
        server.args = cast("list[str]", args or [])
        server.env = cast("dict[str, str]", env or {})
    else:
        url = table.take_str("url")
        if url is None:
            raise ValueError(f"url is required for {type_}")
        server.url = url
        server.token = table.take_str("token") or ""
        if (match := _ENV_REF.match(server.token)) is not None:
            if match[1] not in os.environ:
                raise ValueError(f"token: environment variable {match[1]} is not set")
            server.token = os.environ[match[1]]

    table.warn_unknown()
    return server


@dataclass
class ExpectoConfig:
    shell: str = "/bin/bash"
    model: str = DEFAULT_MODEL
    openai_api_key: str = ""
    openai_base_url: str | None = None
    openai_reasoning_effort: ReasoningEffortLevel | None = None
    settle_ms: int = 500
    settle_timeout_ms: int = 30000
    hotkey: int = DEFAULT_HOTKEY
    colors: Colors = field(default_factory=Colors)
    raw_io_log_file: str | None = None
    log_file: str | None = None
    scrollback_lines: int = 5000
    # None: DEFAULT_CONTEXT_WINDOW is assumed (see context_window()).
    model_context_window: int | None = None
    # Compaction starts at this percentage of the context window.
    compact_thresh_percent: int = 75
    # A single tool result is cut to this percentage of the context window.
    tool_output_max_percent: int = 4
    new_output_max_chars: int = 20000
    # ms between the characters/keys of a tool call typed into the pty;
    # 0 types them one by one without waiting, negative types at once.
    type_interval_ms: float = 10.0
    confirm_level: ConfirmLevel = "unknown"
    # How long commands below confirm_level are shown before they run.
    confirm_delay_ms: int = 10000
    judge_model: str | None = None  # None: same as model
    judge_reasoning_effort: ReasoningEffortLevel | None = "none"
    judge_timeout_ms: int = 10000
    dangerous_patterns_file: str = ""
    allowed_commands_file: str = ""
    agents_md_file: str = ""
    skills_dir: str = ""
    mcp_servers: list[MCPServerConfig] = field(default_factory=list)
    mcp_connect_timeout_ms: int = 10000

    @classmethod
    def load(
        cls,
        config_file: str | None = None,
        config_dir: str | None = None,
    ) -> tuple[ExpectoConfig, list[str]]:
        """Build the effective config: built-in defaults overridden by the
        TOML config file. The API key comes from the environment
        (OPENAI_API_KEY, the only setting that does); CLI flags are applied
        on top by the caller. Returns (config, warnings).

        config_dir (--config-dir) is the directory the default file paths
        are resolved against. An explicitly given config_file that does not
        exist raises FileNotFoundError; the default path is optional.
        Raises ConfigError for invalid TOML and for a key outside a section."""
        config = cls(
            shell=os.environ.get("SHELL", "/bin/bash"),
            openai_api_key=os.environ.get("OPENAI_API_KEY", ""),
            dangerous_patterns_file=config_path("dangerous_patterns.txt", config_dir),
            allowed_commands_file=config_path("allowed_commands.txt", config_dir),
            agents_md_file=config_path("AGENTS.md", config_dir),
            skills_dir=config_path("skills", config_dir),
        )
        warnings: list[str] = []
        path = config_file
        if path is None:
            path = config_path("config.toml", config_dir)
        try:
            with open(path, "rb") as f:
                data = tomllib.load(f)
        except FileNotFoundError:
            if config_file is not None:
                raise
            return config, warnings
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
            raise ConfigError(f"{path}: invalid TOML: {exc}") from exc

        _apply_toml(config, data, path, warnings)
        return config, warnings

    def context_window(self) -> tuple[int, str]:
        """The model's context window in tokens and where it came from:
        "config" when model_context_window is set, "default" otherwise."""
        if self.model_context_window is not None:
            return self.model_context_window, "config"
        return DEFAULT_CONTEXT_WINDOW, "default"

    def tool_output_max_chars(self) -> int:
        """The most characters a single tool result may carry:
        tool_output_max_percent of the context window, in characters."""
        context_window, _ = self.context_window()
        return context_window * self.tool_output_max_percent // 100 * CHARS_PER_TOKEN


_Taker = Callable[[_Table, str], object | None]


def _parsed(parse: Callable[[str], object]) -> _Taker:
    return lambda table, key: table.take_parsed(key, parse)


def _integer(minimum: int = 1, maximum: int | None = None) -> _Taker:
    return lambda table, key: table.take_int(key, minimum, maximum)


def _path(table: _Table, key: str) -> str | None:
    value = table.take_str(key)
    return None if value is None else os.path.expanduser(value)


_STRING: _Taker = _Table.take_str
_EFFORT = _parsed(_choice(REASONING_EFFORT_LEVELS))

# The keys of each section, and how to read their values.
_SETTINGS: dict[str, dict[str, _Taker]] = {
    "llm": {
        "model": _STRING,
        "base_url": _STRING,
        "reasoning_effort": _EFFORT,
        "context_window": _integer(),
    },
    "terminal": {
        "shell": _STRING,
        "hotkey": _parsed(parse_hotkey),
        "scrollback_lines": _integer(),
    },
    "color": {color.name: _parsed(parse_color) for color in fields(Colors)},
    "agent": {
        "agents_md_file": _path,
        "skills_dir": _path,
        "type_interval_ms": _Table.take_float,
        "settle_ms": _integer(),
        "settle_timeout_ms": _integer(),
    },
    "context": {
        "compact_thresh_percent": _integer(maximum=100),
        "new_output_max_chars": _integer(),
        "tool_output_max_percent": _integer(maximum=100),
    },
    "command_approval": {
        "confirm_level": _parsed(_choice(CONFIRM_LEVELS)),
        "confirm_delay_ms": _integer(minimum=0),
        "judge_model": _STRING,
        "judge_reasoning_effort": _EFFORT,
        "judge_timeout_ms": _integer(),
        "dangerous_patterns_file": _path,
    },
    "log": {"log_file": _path, "raw_io_log_file": _path},
}
# The attributes of ExpectoConfig that are not named like their key.
_ATTRIBUTES = {
    "base_url": "openai_base_url",
    "reasoning_effort": "openai_reasoning_effort",
    "context_window": "model_context_window",
}


def _apply_toml(
    config: ExpectoConfig, data: dict[str, object], path: str, warnings: list[str],
) -> None:
    root = _Table(data, path, warnings)
    root.reject_api_key()
    for key, value in data.items():
        # Ignoring such a key with a warning, like an unknown one, could
        # send the API key of another service to the default base_url.
        if not isinstance(value, dict) and key != "api_key":
            raise ConfigError(
                f"{path}: {key}: settings must be in a section, such as [llm]",
            )

    for name, settings in _SETTINGS.items():
        section = root.take_section(name)
        if name == "llm":
            section.reject_api_key()
        values = {
            _ATTRIBUTES.get(key, key): value for key, take in settings.items()
            if (value := take(section, key)) is not None
        }
        if name == "color":
            values = {"colors": replace(config.colors, **values)}
        for attribute, value in values.items():
            setattr(config, attribute, value)
        section.warn_unknown()
    # Here "" differs from an absent key: it unsets the default.
    approval = cast("dict[str, object]", data.get("command_approval", {}))
    if approval.get("judge_reasoning_effort") == "":
        config.judge_reasoning_effort = None

    mcp = root.take_section("mcp")
    if (v := mcp.take_int("connect_timeout_ms")) is not None:
        config.mcp_connect_timeout_ms = v
    for name, raw in mcp.take_rest().items():
        prefix = f"{path}: mcp.{name}"
        try:
            config.mcp_servers.append(_parse_mcp_server(name, raw, prefix, warnings))
        except ValueError as exc:
            warnings.append(f"{prefix}: {exc}; server ignored")

    root.warn_unknown("section")
