from __future__ import annotations

from pathlib import Path

import pytest

from expecto.config import (
    DEFAULT_CONTEXT_WINDOW,
    DEFAULT_HOTKEY,
    DEFAULT_MODEL,
    ConfigError,
    ExpectoConfig,
    config_dir,
    default_agents_md_file,
    default_config_file,
    default_dangerous_patterns_file,
    default_env_file,
    default_skills_dir,
    parse_hotkey,
)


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


def _load_toml(tmp_path: Path, text: str) -> tuple[ExpectoConfig, list[str]]:
    path = tmp_path / "config.toml"
    path.write_text(text)
    return ExpectoConfig.load(str(path))


class TestConfigDir:
    def test_defaults_to_home_expecto(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        assert config_dir() == str(tmp_path / ".expecto")
        assert default_config_file() == str(tmp_path / ".expecto" / "config.toml")

    def test_override_is_used_for_every_default_path(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        assert config_dir("~/elsewhere") == str(tmp_path / "elsewhere")
        assert default_config_file("/conf") == "/conf/config.toml"
        assert default_env_file("/conf") == "/conf/.env"
        assert default_agents_md_file("/conf") == "/conf/AGENTS.md"
        assert default_skills_dir("/conf") == "/conf/skills"
        assert default_dangerous_patterns_file("/conf") == "/conf/dangerous_patterns.txt"

    def test_config_dir_feeds_the_loaded_defaults(self, tmp_path: Path) -> None:
        config, warnings = ExpectoConfig.load(config_dir=str(tmp_path))
        assert warnings == []
        assert config.agents_md_file == str(tmp_path / "AGENTS.md")
        assert config.dangerous_patterns_file == str(tmp_path / "dangerous_patterns.txt")
        assert config.allowed_commands_file == str(tmp_path / "allowed_commands.txt")

    def test_config_dir_holds_the_default_config_file(self, tmp_path: Path) -> None:
        (tmp_path / "config.toml").write_text('[llm]\nmodel = "dir-model"\n')
        config, warnings = ExpectoConfig.load(config_dir=str(tmp_path))
        assert warnings == []
        assert config.model == "dir-model"


class TestDefaults:
    def test_no_config_file(self, isolated_home: Path) -> None:
        config, warnings = ExpectoConfig.load()
        assert warnings == []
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
        assert config.dangerous_patterns_file == default_dangerous_patterns_file()
        assert config.agents_md_file == default_agents_md_file()
        assert config.skills_dir == default_skills_dir()
        assert config.model_context_window is None
        assert config.compact_thresh_percent == 75
        assert config.tool_output_max_percent == 4
        assert config.new_output_max_chars == 20000

    def test_api_key_from_env(
        self, isolated_home: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        config, _ = ExpectoConfig.load()
        assert config.openai_api_key == "sk-test"

    def test_default_config_path_is_read(self, isolated_home: Path) -> None:
        config_path = isolated_home / ".expecto" / "config.toml"
        config_path.parent.mkdir(parents=True)
        config_path.write_text('[llm]\nmodel = "my-model"\n')
        config, warnings = ExpectoConfig.load()
        assert warnings == []
        assert config.model == "my-model"


class TestConfigFile:
    def test_full_config_applies(self, isolated_home: Path, tmp_path: Path) -> None:
        config, warnings = _load_toml(tmp_path, """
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
        assert warnings == []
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
        config, warnings = _load_toml(tmp_path, '[llm]\nmodel = "m"\n')
        assert warnings == []
        assert config.mcp_servers == []

    def test_empty_string_means_unset(self, isolated_home: Path, tmp_path: Path) -> None:
        config, warnings = _load_toml(tmp_path, """
[llm]
base_url = ""
reasoning_effort = ""

[log]
log_file = ""
""")
        assert warnings == []
        assert config.log_file is None
        assert config.openai_base_url is None
        assert config.openai_reasoning_effort is None

    def test_unknown_keys_warn(self, isolated_home: Path, tmp_path: Path) -> None:
        config, warnings = _load_toml(tmp_path, """
[llm]
modle = "typo"

[terminal]
scrollbak_lines = 100
""")
        assert config.scrollback_lines == 5000
        assert config.model == DEFAULT_MODEL
        assert any("scrollbak_lines" in w and "unknown key" in w for w in warnings)
        assert any("modle" in w and "unknown key" in w for w in warnings)

    def test_wrong_types_warn_and_keep_defaults(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        config, warnings = _load_toml(tmp_path, """
[terminal]
scrollback_lines = "many"
shell = 3

[agent]
settle_ms = true
""")
        assert config.scrollback_lines == 5000
        assert config.settle_ms == 500
        assert config.shell == "/bin/testsh"
        assert len(warnings) == 3

    def test_leftover_max_steps_is_an_unknown_key(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        """max_steps was removed (no step limit); an old config still
        loads, with a warning."""
        _, warnings = _load_toml(tmp_path, "[agent]\nmax_steps = 15\n")
        assert any("max_steps" in w and "unknown key" in w for w in warnings)

    @pytest.mark.parametrize("value", ["0", "101", "-5", '"75"'])
    def test_compact_thresh_percent_out_of_range_warns(
        self, isolated_home: Path, tmp_path: Path, value: str,
    ) -> None:
        config, warnings = _load_toml(
            tmp_path, f"[context]\ncompact_thresh_percent = {value}\n",
        )
        assert config.compact_thresh_percent == 75
        assert any(
            "compact_thresh_percent" in w and "from 1 to 100" in w
            for w in warnings
        )

    def test_compact_thresh_percent_accepts_bounds(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        for value in (1, 100):
            config, warnings = _load_toml(
                tmp_path, f"[context]\ncompact_thresh_percent = {value}\n",
            )
            assert warnings == []
            assert config.compact_thresh_percent == value

    @pytest.mark.parametrize("value", ["0", "101", '"4"'])
    def test_tool_output_max_percent_out_of_range_warns(
        self, isolated_home: Path, tmp_path: Path, value: str,
    ) -> None:
        config, warnings = _load_toml(
            tmp_path, f"[context]\ntool_output_max_percent = {value}\n",
        )
        assert config.tool_output_max_percent == 4
        assert any(
            "tool_output_max_percent" in w and "from 1 to 100" in w
            for w in warnings
        )

    @pytest.mark.parametrize("value", ["0", "-1", '"32k"'])
    def test_invalid_model_context_window_warns(
        self, isolated_home: Path, tmp_path: Path, value: str,
    ) -> None:
        config, warnings = _load_toml(
            tmp_path, f"[llm]\ncontext_window = {value}\n",
        )
        assert config.model_context_window is None
        assert any("context_window" in w for w in warnings)

    def test_leftover_compact_thresh_is_an_unknown_key(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        """compact_thresh (tokens) became compact_thresh_percent."""
        config, warnings = _load_toml(tmp_path, "[context]\ncompact_thresh = 100000\n")
        assert config.compact_thresh_percent == 75
        assert any("compact_thresh" in w and "unknown key" in w for w in warnings)

    def test_type_interval_ms_default(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        config, warnings = _load_toml(tmp_path, "")
        assert warnings == []
        assert config.type_interval_ms == 10.0

    @pytest.mark.parametrize(
        ("value", "expected"),
        [("30", 30.0), ("12.5", 12.5), ("0", 0.0), ("-1", -1.0)],
    )
    def test_type_interval_ms_accepts_numbers(
        self, isolated_home: Path, tmp_path: Path, value: str, expected: float,
    ) -> None:
        config, warnings = _load_toml(
            tmp_path, f"[agent]\ntype_interval_ms = {value}\n",
        )
        assert warnings == []
        assert config.type_interval_ms == expected

    @pytest.mark.parametrize("value", ['"30"', "true"])
    def test_type_interval_ms_rejects_non_numbers(
        self, isolated_home: Path, tmp_path: Path, value: str,
    ) -> None:
        config, warnings = _load_toml(
            tmp_path, f"[agent]\ntype_interval_ms = {value}\n",
        )
        assert config.type_interval_ms == 10.0
        assert any(
            "type_interval_ms" in w and "expected a number" in w
            for w in warnings
        )

    def test_invalid_confirm_level_warns(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        config, warnings = _load_toml(tmp_path, '[command_approval]\nconfirm_level = "detructive"\n')
        assert config.confirm_level == "unknown"
        assert any("confirm_level" in w for w in warnings)

    def test_empty_judge_reasoning_effort_is_not_sent(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        config, warnings = _load_toml(tmp_path, '[command_approval]\njudge_reasoning_effort = ""\n')
        assert warnings == []
        assert config.judge_reasoning_effort is None

    def test_invalid_judge_reasoning_effort_warns(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        config, warnings = _load_toml(tmp_path, '[command_approval]\njudge_reasoning_effort = "turbo"\n')
        assert config.judge_reasoning_effort == "none"
        assert any("judge_reasoning_effort" in w for w in warnings)

    def test_invalid_reasoning_effort_warns(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        config, warnings = _load_toml(tmp_path, '[llm]\nreasoning_effort = "turbo"\n')
        assert config.openai_reasoning_effort is None
        assert any("reasoning_effort" in w for w in warnings)

    def test_api_key_in_file_is_rejected(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        config, warnings = _load_toml(tmp_path, '[llm]\napi_key = "sk-in-file"\n')
        assert config.openai_api_key == ""
        assert any("api_key" in w and "OPENAI_API_KEY" in w for w in warnings)

    def test_invalid_toml_warns_and_uses_defaults(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        config, warnings = _load_toml(tmp_path, "[terminal]\nshell = not quoted\n")
        assert config.model == DEFAULT_MODEL
        assert config.shell == "/bin/testsh"
        assert any("invalid TOML" in w for w in warnings)

    @pytest.mark.parametrize("text", [
        'base_url = "http://localhost/v1"\n',
        'color = "#808080"\n[llm]\nmodel = "m"\n',
        'llm = "m"\n',
    ])
    def test_key_outside_a_section_is_an_error(
        self, isolated_home: Path, tmp_path: Path, text: str,
    ) -> None:
        with pytest.raises(ConfigError, match="must be in a section"):
            _load_toml(tmp_path, text)

    def test_unknown_section_warns(self, isolated_home: Path, tmp_path: Path) -> None:
        config, warnings = _load_toml(tmp_path, '[lm]\nmodel = "m"\n')
        assert config.model == DEFAULT_MODEL
        assert any("lm: unknown section" in w for w in warnings)

    def test_key_of_another_section_is_unknown(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        _, warnings = _load_toml(tmp_path, '[terminal]\nmodel = "m"\n')
        assert any("terminal: model: unknown key" in w for w in warnings)

    def test_top_level_api_key_is_rejected(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        config, warnings = _load_toml(tmp_path, 'api_key = "sk-in-file"\n')
        assert config.openai_api_key == ""
        assert any("OPENAI_API_KEY" in w for w in warnings)

    def test_explicit_missing_file_raises(self, isolated_home: Path, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            ExpectoConfig.load(str(tmp_path / "nonexistent.toml"))

    def test_invalid_hotkey_warns(self, isolated_home: Path, tmp_path: Path) -> None:
        config, warnings = _load_toml(tmp_path, '[terminal]\nhotkey = "super-x"\n')
        assert config.hotkey == DEFAULT_HOTKEY
        assert any("hotkey" in w for w in warnings)

    def test_reserved_hotkey_warns(self, isolated_home: Path, tmp_path: Path) -> None:
        config, warnings = _load_toml(tmp_path, '[terminal]\nhotkey = "ctrl-c"\n')
        assert config.hotkey == DEFAULT_HOTKEY
        assert any("Ctrl-C" in w for w in warnings)

    def test_color(self, isolated_home: Path, tmp_path: Path) -> None:
        config, warnings = _load_toml(tmp_path, '[terminal]\ncolor = "#808080"\n')
        assert config.color == "38;2;128;128;128"
        assert warnings == []

    def test_invalid_color_warns(self, isolated_home: Path, tmp_path: Path) -> None:
        config, warnings = _load_toml(tmp_path, '[terminal]\ncolor = "1;36"\n')
        assert config.color == "90"
        assert any("color" in w for w in warnings)


    def test_slash_command_color(self, isolated_home: Path, tmp_path: Path) -> None:
        for value, expected, warned in (
            ("#ffcc00", "38;2;255;204;0", False), ("", "36", False), ("red", "36", True),
        ):
            config, warnings = _load_toml(
                tmp_path, f'[terminal]\nslash_command_color = "{value}"\n',
            )
            assert config.slash_command_color == expected
            assert any("slash_command_color" in w for w in warnings) == warned

    def test_query_color(self, isolated_home: Path, tmp_path: Path) -> None:
        config, warnings = _load_toml(tmp_path, '[terminal]\nquery_color = "#ffcc00"\n')
        assert config.query_color == "38;2;255;204;0"
        assert config.color == "90"
        assert warnings == []

    def test_query_color_defaults_to_unset(
        self, isolated_home: Path, tmp_path: Path
    ) -> None:
        config, warnings = _load_toml(tmp_path, '[terminal]\nquery_color = ""\n')
        assert config.query_color is None
        assert warnings == []

    def test_invalid_query_color_warns(
        self, isolated_home: Path, tmp_path: Path
    ) -> None:
        config, warnings = _load_toml(tmp_path, '[terminal]\nquery_color = "yellow"\n')
        assert config.query_color is None
        assert any("query_color" in w for w in warnings)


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
        config, warnings = _load_toml(tmp_path, """
[mcp]
connect_timeout_ms = 3000

[mcp.S]
type = "stdio"
command = "server"
""")
        assert warnings == []
        assert config.mcp_connect_timeout_ms == 3000
        assert [s.name for s in config.mcp_servers] == ["S"]

    def test_all_transports(self, isolated_home: Path, tmp_path: Path) -> None:
        config, warnings = _load_toml(tmp_path, """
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
        assert warnings == []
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
        config, warnings = _load_toml(tmp_path, """
[mcp.S]
type = "stdio"
command = "server"
""")
        assert warnings == []
        assert config.mcp_servers[0].args == []
        assert config.mcp_servers[0].env == {}

    def test_token_expands_environment_variable(
        self, isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("EXPECTO_TEST_TOKEN", "secret-value")
        config, warnings = _load_toml(tmp_path, """
[mcp.A]
type = "sse"
url = "http://localhost:9000/sse"
token = "$EXPECTO_TEST_TOKEN"

[mcp.B]
type = "sse"
url = "http://localhost:9000/sse"
token = "${EXPECTO_TEST_TOKEN}"
""")
        assert warnings == []
        assert [s.token for s in config.mcp_servers] == ["secret-value"] * 2

    def test_unset_token_variable_skips_the_server(
        self, isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("EXPECTO_TEST_TOKEN", raising=False)
        config, warnings = _load_toml(tmp_path, """
[mcp.A]
type = "sse"
url = "http://localhost:9000/sse"
token = "$EXPECTO_TEST_TOKEN"
""")
        assert config.mcp_servers == []
        assert any("EXPECTO_TEST_TOKEN is not set" in w for w in warnings)

    def test_invalid_server_is_skipped_others_kept(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        config, warnings = _load_toml(tmp_path, """
[mcp.BAD_TYPE]
type = "carrier-pigeon"
url = "http://localhost:9000/sse"

[mcp.NO_TYPE]
command = "server"

[mcp.NO_COMMAND]
type = "stdio"

[mcp.NO_URL]
type = "sse"

[mcp.GOOD]
type = "stdio"
command = "server"
""")
        assert [s.name for s in config.mcp_servers] == ["GOOD"]
        assert any("BAD_TYPE" in w and "type" in w for w in warnings)
        assert any("NO_TYPE" in w and "type" in w for w in warnings)
        assert any("NO_COMMAND" in w and "command is required" in w for w in warnings)
        assert any("NO_URL" in w and "url is required" in w for w in warnings)

    def test_wrong_value_types_warn(self, isolated_home: Path, tmp_path: Path) -> None:
        config, warnings = _load_toml(tmp_path, """
[mcp.S]
type = "stdio"
command = "server"
args = "not-a-list"
env = { N = 1 }
""")
        assert config.mcp_servers[0].args == []
        assert config.mcp_servers[0].env == {}
        assert any("args" in w for w in warnings)
        assert any("env" in w for w in warnings)

    def test_unknown_server_key_warns(self, isolated_home: Path, tmp_path: Path) -> None:
        config, warnings = _load_toml(tmp_path, """
[mcp.S]
type = "stdio"
command = "server"
prot = "typo"
""")
        assert [s.name for s in config.mcp_servers] == ["S"]
        assert any("mcp.S" in w and "prot" in w and "unknown key" in w for w in warnings)

    def test_mcp_is_not_reported_as_an_unknown_key(
        self, isolated_home: Path, tmp_path: Path,
    ) -> None:
        _, warnings = _load_toml(tmp_path, """
[mcp.S]
type = "stdio"
command = "server"
""")
        assert not any("mcp" in w and "unknown key" in w for w in warnings)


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
