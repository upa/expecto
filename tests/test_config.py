from __future__ import annotations

from pathlib import Path

import pytest

from expecto.config import (
    DEFAULT_CONTEXT_WINDOW,
    DEFAULT_HOTKEY,
    DEFAULT_MODEL,
    ConfigError,
    ExpectoConfig,
    config_path,
    parse_hotkey,
)
from expecto.style import Colors


@pytest.fixture
def isolated_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point HOME at an empty temp dir and clear the env vars that
    ExpectoConfig.load() reads."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("SHELL", "/bin/testsh")
    return home


def _load_toml(tmp_path: Path, text: str) -> ExpectoConfig:
    path = tmp_path / "config.toml"
    path.write_text(text)
    return ExpectoConfig.load(str(path))


def _problems(tmp_path: Path, text: str) -> list[str]:
    """What is wrong with a config file, without its path."""
    with pytest.raises(ConfigError) as exc_info:
        _load_toml(tmp_path, text)
    prefix = f"{tmp_path / 'config.toml'}: "
    assert all(p.startswith(prefix) for p in exc_info.value.problems)
    return [p.removeprefix(prefix) for p in exc_info.value.problems]


class TestConfigDir:
    def test_defaults_to_home_expecto(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        assert config_path("config.toml") == str(tmp_path / ".expecto" / "config.toml")

    def test_override(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        assert config_path("skills", "~/elsewhere") == str(tmp_path / "elsewhere/skills")
        assert config_path(".env", "/conf") == "/conf/.env"

    def test_config_dir_feeds_the_loaded_defaults(self, tmp_path: Path) -> None:
        config = ExpectoConfig.load(config_dir=str(tmp_path))
        assert config.agents_md_file == str(tmp_path / "AGENTS.md")
        assert config.dangerous_patterns_file == str(tmp_path / "dangerous_patterns.txt")
        assert config.allowed_commands_file == str(tmp_path / "allowed_commands.txt")

    def test_config_dir_holds_the_default_config_file(self, tmp_path: Path) -> None:
        (tmp_path / "config.toml").write_text('[llm]\nmodel = "dir-model"\n')
        config = ExpectoConfig.load(config_dir=str(tmp_path))
        assert config.model == "dir-model"


class TestDefaults:
    def test_no_config_file(self, isolated_home: Path) -> None:
        config = ExpectoConfig.load()
        assert config.model == DEFAULT_MODEL
        assert config.shell == "/bin/testsh"
        assert config.openai_api_key == ""
        assert config.openai_base_url is None
        assert config.openai_reasoning_effort is None
        assert config.hotkey == DEFAULT_HOTKEY
        assert config.confirm_level == "unknown"
        assert config.confirm_delay_ms == 10000
        assert config.judge_model is None
        assert config.judge_reasoning_effort == "none"
        assert config.judge_timeout_ms == 10000
        assert config.scrollback_lines == 5000
        assert config.settle_ms == 500
        assert config.settle_timeout_ms == 30000
        assert config.log_file is None
        assert config.raw_io_log_file is None
        assert config.dangerous_patterns_file == config_path("dangerous_patterns.txt")
        assert config.agents_md_file == config_path("AGENTS.md")
        assert config.skills_dir == config_path("skills")
        assert config.model_context_window is None
        assert config.compact_thresh_percent == 75
        assert config.tool_output_max_percent == 4
        assert config.new_output_max_chars == 20000

    def test_api_key_from_env(
        self, isolated_home: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        config = ExpectoConfig.load()
        assert config.openai_api_key == "sk-test"

    def test_default_config_path_is_read(self, isolated_home: Path) -> None:
        path = isolated_home / ".expecto" / "config.toml"
        path.parent.mkdir(parents=True)
        path.write_text('[llm]\nmodel = "my-model"\n')
        config = ExpectoConfig.load()
        assert config.model == "my-model"


class TestConfigFile:
    def test_full_config_applies(self, isolated_home: Path, tmp_path: Path) -> None:
        config = _load_toml(tmp_path, """
[llm]
model = "main-model"
base_url = "https://main.api/v1"
reasoning_effort = "high"
context_window = 32768

[terminal]
shell = "/usr/bin/fish"
hotkey = "ctrl-]"
scrollback_lines = 1000

[agent]
settle_ms = 300
settle_timeout_ms = 10000
agents_md_file = "~/AGENTS.md"
skills_dir = "~/skills"

[context]
compact_thresh_percent = 60
tool_output_max_percent = 10
new_output_max_chars = 5000

[command_approval]
confirm_level = "mutating"
confirm_delay_ms = 0
judge_model = "small-model"
judge_reasoning_effort = "low"
judge_timeout_ms = 3000
dangerous_patterns_file = "~/patterns.txt"

[log]
log_file = "~/expecto.jsonl"
raw_io_log_file = "~/raw.log"
""")
        assert config.shell == "/usr/bin/fish"
        assert config.hotkey == 0x1D
        assert config.confirm_level == "mutating"
        assert config.confirm_delay_ms == 0
        assert config.judge_model == "small-model"
        assert config.judge_reasoning_effort == "low"
        assert config.judge_timeout_ms == 3000
        assert config.scrollback_lines == 1000
        assert config.settle_ms == 300
        assert config.settle_timeout_ms == 10000
        assert config.log_file == str(isolated_home / "expecto.jsonl")
        assert config.raw_io_log_file == str(isolated_home / "raw.log")
        assert config.dangerous_patterns_file == str(isolated_home / "patterns.txt")
        assert config.agents_md_file == str(isolated_home / "AGENTS.md")
        assert config.skills_dir == str(isolated_home / "skills")
        assert config.model == "main-model"
        assert config.openai_base_url == "https://main.api/v1"
        assert config.openai_reasoning_effort == "high"
        assert config.model_context_window == 32768
        assert config.compact_thresh_percent == 60
        assert config.tool_output_max_percent == 10
        assert config.new_output_max_chars == 5000

    def test_no_mcp_section_means_no_servers(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        config = _load_toml(tmp_path, '[llm]\nmodel = "m"\n')
        assert config.mcp_servers == []

    def test_empty_string_means_unset(self, isolated_home: Path, tmp_path: Path) -> None:
        config = _load_toml(tmp_path, """
[llm]
base_url = ""
reasoning_effort = ""

[log]
log_file = ""
""")
        assert config.log_file is None
        assert config.openai_base_url is None
        assert config.openai_reasoning_effort is None

    @pytest.mark.parametrize(("text", "problem"), [
        ('[llm]\nmodle = "typo"', "llm: modle: unknown key"),
        ('[llm]\nbase_ulr = "http://localhost/v1"', "llm: base_ulr: unknown key"),
        ('[terminal]\nmodel = "m"', "terminal: model: unknown key"),
        ('[llm]\nbase_url = 3', "llm: base_url: expected a string, got 3"),
        ('[terminal]\nscrollback_lines = "many"',
         "terminal: scrollback_lines: expected a positive integer, got 'many'"),
        ("[agent]\nsettle_ms = true",
         "agent: settle_ms: expected a positive integer, got True"),
        ("[llm]\ncontext_window = 0",
         "llm: context_window: expected a positive integer, got 0"),
        ("[command_approval]\nconfirm_delay_ms = -1",
         "command_approval: confirm_delay_ms: expected an integer >= 0, got -1"),
        ("[context]\ncompact_thresh_percent = 0",
         "context: compact_thresh_percent: expected an integer from 1 to 100, got 0"),
        ("[context]\ntool_output_max_percent = 101",
         "context: tool_output_max_percent: expected an integer from 1 to 100, got 101"),
        ('[agent]\ntype_interval_ms = "30"',
         "agent: type_interval_ms: expected a number, got '30'"),
        ("[agent]\ntype_interval_ms = true",
         "agent: type_interval_ms: expected a number, got True"),
        ('[command_approval]\nconfirm_level = "detructive"',
         "command_approval: confirm_level: must be one of mutating, unknown, "
         "destructive, never, got 'detructive'"),
        ("[mcp]\nconnect_timeout_ms = 0",
         "mcp: connect_timeout_ms: expected a positive integer, got 0"),
    ])
    def test_invalid_key_or_value_is_an_error(
        self, isolated_home: Path, tmp_path: Path, text: str, problem: str,
    ) -> None:
        assert _problems(tmp_path, text) == [problem]

    @pytest.mark.parametrize(("text", "expected"), [
        ('[llm]\nreasoning_effort = "turbo"', "reasoning_effort: must be one of"),
        ('[command_approval]\njudge_reasoning_effort = "turbo"',
         "judge_reasoning_effort: must be one of"),
        ('[terminal]\nhotkey = "super-x"', "hotkey: invalid hotkey"),
        ('[terminal]\nhotkey = "ctrl-c"', "conflicts with Ctrl-C"),
        ('[color]\ntext = "1;36"', "color: text: "),
    ])
    def test_value_that_cannot_be_parsed_is_an_error(
        self, isolated_home: Path, tmp_path: Path, text: str, expected: str,
    ) -> None:
        [problem] = _problems(tmp_path, text)
        assert expected in problem

    def test_all_problems_are_reported(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        assert _problems(tmp_path, """
[llm]
modle = "typo"

[terminal]
shell = 3

[mcp.S]
type = "stdio"
""") == [
            "llm: modle: unknown key",
            "terminal: shell: expected a string, got 3",
            "mcp: S: command: is required",
        ]

    def test_compact_thresh_percent_accepts_bounds(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        for value in (1, 100):
            config = _load_toml(
                tmp_path, f"[context]\ncompact_thresh_percent = {value}\n",
            )
            assert config.compact_thresh_percent == value

    def test_type_interval_ms_default(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        config = _load_toml(tmp_path, "")
        assert config.type_interval_ms == 10.0

    @pytest.mark.parametrize(
        ("value", "expected"),
        [("30", 30.0), ("12.5", 12.5), ("0", 0.0), ("-1", -1.0)],
    )
    def test_type_interval_ms_accepts_numbers(
        self, isolated_home: Path, tmp_path: Path, value: str, expected: float,
    ) -> None:
        config = _load_toml(
            tmp_path, f"[agent]\ntype_interval_ms = {value}\n",
        )
        assert config.type_interval_ms == expected

    def test_empty_judge_reasoning_effort_is_not_sent(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        config = _load_toml(tmp_path, '[command_approval]\njudge_reasoning_effort = ""\n')
        assert config.judge_reasoning_effort is None

    @pytest.mark.parametrize("section", ["", "[llm]\n"])
    def test_api_key_in_file_is_an_error(
        self, isolated_home: Path, tmp_path: Path, section: str,
    ) -> None:
        [problem] = _problems(tmp_path, f'{section}api_key = "sk-in-file"\n')
        assert "OPENAI_API_KEY" in problem
        assert "sk-in-file" not in problem

    @pytest.mark.parametrize("content", [
        b'[llm]\nbase_url = "http://localhost/v1"\n[terminal]\nshell = not quoted\n',
        b'[llm]\nbase_url = "http://localhost/\xff"\n',
    ])
    def test_invalid_toml_is_an_error(
        self, isolated_home: Path, tmp_path: Path, content: bytes,
    ) -> None:
        path = tmp_path / "broken.toml"
        path.write_bytes(content)
        with pytest.raises(ConfigError, match="broken.toml: invalid TOML"):
            ExpectoConfig.load(str(path))

    @pytest.mark.parametrize(("text", "problem"), [
        ('base_url = "http://localhost/v1"',
         "base_url: no such section; settings must be in one, such as [llm]"),
        ('[lm]\nmodel = "m"',
         "lm: no such section; settings must be in one, such as [llm]"),
        ('llm = "m"', "llm: expected a section, got 'm'"),
    ])
    def test_not_a_section_is_an_error(
        self, isolated_home: Path, tmp_path: Path, text: str, problem: str,
    ) -> None:
        assert _problems(tmp_path, text) == [problem]

    def test_explicit_missing_file_raises(self, isolated_home: Path, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            ExpectoConfig.load(str(tmp_path / "nonexistent.toml"))

    def test_colors(self, isolated_home: Path, tmp_path: Path) -> None:
        config = _load_toml(
            tmp_path,
            '[color]\ntext = "#808080"\nquery = "white"\nslash_command = "blue"\n'
            'code = "bright-green"\n'
            'action = "bright-red"\nnotice = "magenta"\nproblem = "black"\n',
        )
        assert config.colors == Colors(
            "38;2;128;128;128", "37", "34", "92", "91", "35", "30",
        )

    def test_empty_color_keeps_the_default(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        config = _load_toml(tmp_path, '[color]\nquery = ""\nnotice = "blue"\n')
        assert config.colors == Colors(notice="34")


class TestContextWindow:
    def test_default_when_unset(self) -> None:
        config = ExpectoConfig()
        assert config.context_window() == (DEFAULT_CONTEXT_WINDOW, "default")

    def test_configured_value_wins(self) -> None:
        config = ExpectoConfig(model_context_window=32768)
        assert config.context_window() == (32768, "config")

    def test_tool_output_max_chars_follows_the_window(self) -> None:
        # 4% of 128000 tokens, at 4 chars per token.
        assert ExpectoConfig().tool_output_max_chars() == 20480
        config = ExpectoConfig(model_context_window=32768, tool_output_max_percent=10)
        assert config.tool_output_max_chars() == 3276 * 4


class TestMCPServers:
    def test_connect_timeout_is_not_a_server(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        config = _load_toml(tmp_path, """
[mcp]
connect_timeout_ms = 3000

[mcp.S]
type = "stdio"
command = "server"
""")
        assert config.mcp_connect_timeout_ms == 3000
        assert [s.name for s in config.mcp_servers] == ["S"]

    def test_all_transports(self, isolated_home: Path, tmp_path: Path) -> None:
        config = _load_toml(tmp_path, """
[mcp.SERVER1]
type = "stdio"
command = "npx"
args = ["arg1", "arg2"]
env = { FOO = "bar" }

[mcp.SERVER2]
type = "sse"
url = "http://localhost:9000/sse"
token = "TOKEN"

[mcp.SERVER3]
type = "streamable-http"
url = "http://localhost:9001/mcp"
""")
        stdio, sse, http = config.mcp_servers
        assert (stdio.name, stdio.type) == ("SERVER1", "stdio")
        assert stdio.command == "npx"
        assert stdio.args == ["arg1", "arg2"]
        assert stdio.env == {"FOO": "bar"}
        assert (sse.name, sse.type, sse.url) == (
            "SERVER2", "sse", "http://localhost:9000/sse",
        )
        assert sse.token == "TOKEN"
        assert (http.name, http.type) == ("SERVER3", "streamable-http")
        assert http.token == ""

    def test_optional_stdio_keys_default_to_empty(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        config = _load_toml(tmp_path, """
[mcp.S]
type = "stdio"
command = "server"
""")
        assert config.mcp_servers[0].args == []
        assert config.mcp_servers[0].env == {}

    def test_token_expands_environment_variable(
        self, isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("EXPECTO_TEST_TOKEN", "secret-value")
        config = _load_toml(tmp_path, """
[mcp.A]
type = "sse"
url = "http://localhost:9000/sse"
token = "$EXPECTO_TEST_TOKEN"

[mcp.B]
type = "sse"
url = "http://localhost:9000/sse"
token = "${EXPECTO_TEST_TOKEN}"
""")
        assert [s.token for s in config.mcp_servers] == ["secret-value"] * 2

    def test_unset_token_variable_is_an_error(
        self, isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("EXPECTO_TEST_TOKEN", raising=False)
        assert _problems(tmp_path, """
[mcp.A]
type = "sse"
url = "http://localhost:9000/sse"
token = "$EXPECTO_TEST_TOKEN"
""") == ["mcp: A: token: environment variable EXPECTO_TEST_TOKEN is not set"]

    @pytest.mark.parametrize(("text", "problem"), [
        ('type = "carrier-pigeon"\nurl = "http://localhost:9000/sse"',
         "type: must be one of stdio, sse, streamable-http, got 'carrier-pigeon'"),
        ('command = "server"', "type: is required"),
        ('type = "stdio"', "command: is required"),
        ('type = "stdio"\ncommand = 3', "command: expected a string, got 3"),
        ('type = "sse"\nurl = ""', "url: is required"),
        ('type = "stdio"\ncommand = "server"\nargs = "not-a-list"',
         "args: expected a list of strings, got 'not-a-list'"),
        ('type = "stdio"\ncommand = "server"\nenv = { N = 1 }',
         "env: expected a table of strings, got {'N': 1}"),
        ('type = "stdio"\ncommand = "server"\nprot = "typo"', "prot: unknown key"),
    ])
    def test_invalid_server_is_an_error(
        self, isolated_home: Path, tmp_path: Path, text: str, problem: str,
    ) -> None:
        assert _problems(tmp_path, f"[mcp.S]\n{text}\n") == [f"mcp: S: {problem}"]


class TestParseHotkey:
    def test_letters(self) -> None:
        assert parse_hotkey("ctrl-a") == 0x01
        assert parse_hotkey("ctrl-z") == 0x1A

    def test_special_characters(self) -> None:
        assert parse_hotkey("ctrl-/") == 0x1F
        assert parse_hotkey("ctrl-]") == 0x1D
        assert parse_hotkey("ctrl-\\") == 0x1C
        assert parse_hotkey("ctrl-^") == 0x1E
        assert parse_hotkey("ctrl-@") == 0x00
        assert parse_hotkey("ctrl-_") == 0x1F

    def test_case_and_whitespace_insensitive(self) -> None:
        assert parse_hotkey(" Ctrl-A ") == 0x01
        assert parse_hotkey("CTRL-/") == 0x1F

    def test_reserved_keys_rejected(self) -> None:
        with pytest.raises(ValueError, match="Ctrl-C"):
            parse_hotkey("ctrl-c")
        with pytest.raises(ValueError, match="Enter"):
            parse_hotkey("ctrl-m")

    def test_malformed_specs_rejected(self) -> None:
        for spec in ("", "a", "alt-a", "ctrl-", "ctrl-ab", "ctrl"):
            with pytest.raises(ValueError):
                parse_hotkey(spec)
