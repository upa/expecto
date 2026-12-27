from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path

import openai
import pytest

from expecto.config import ExpectoConfig, MCPServerConfig
from expecto.input_router import InputRouter
from expecto.io_relay import IORelay
from expecto.judge import Judge
from expecto.llm_client import HandoffSummary, LLMClient, TokenUsage
from expecto.mcp_client import MCPManager, MCPTool
from expecto.screen_buffer import ScreenBuffer
from expecto.skills import Skill
from expecto.slash_commands import (
    SlashCommand,
    SlashCommandRunner,
    builtin_commands,
    is_slash_command,
)
from tests.mcp_inprocess import skill_entry


def _relay() -> IORelay:
    router = InputRouter(
        write_to_pty=lambda d: None,
        on_query_submit=lambda q: None,
        on_query_cancel=lambda: None,
    )
    return IORelay(input_router=router, screen_buffer=ScreenBuffer())


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/", True), ("/model x", True), ("/var/log を見て", True),
        (" /model x", False), ("", False), ("ls /", False), ("／model", False),
    ],
)
def test_is_slash_command(text: str, expected: bool) -> None:
    assert is_slash_command(text) is expected


class Terminal:
    """The outer terminal of a runner, and what it typed into the child."""

    def __init__(self) -> None:
        self._read_fd, self.fd = os.pipe()
        self.typed: list[bytes] = []

    def lines(self) -> list[str]:
        os.close(self.fd)
        self.fd = -1
        with open(self._read_fd, "rb", closefd=False) as f:
            spinning, _, shown = f.read().decode().rpartition("\x1b8\x1b[X")
        assert "⠋" in spinning
        assert shown.startswith("\r\n")
        assert shown.endswith("\x1b[0m")
        return re.sub(r"\x1b\[\d+m", "", shown[2:]).split("\r\n")

    def close(self) -> None:
        for fd in (self._read_fd, self.fd):
            if fd >= 0:
                os.close(fd)


@pytest.fixture
def terminal() -> Iterator[Terminal]:
    t = Terminal()
    yield t
    t.close()


Shown = Callable[[str], Awaitable[list[str]]]


class TestRunner:
    @pytest.fixture
    def received(self) -> list[str]:
        return []

    @pytest.fixture
    def run(self, terminal: Terminal, received: list[str]) -> Shown:
        async def echo(args: str) -> str:
            received.append(args)
            return f"got {args}\ntwice"

        async def bare(args: str) -> str:
            received.append(args)
            return "done"

        async def broken(args: str) -> str:
            raise RuntimeError(args)

        runner = SlashCommandRunner(
            [
                SlashCommand("echo", "[text]", "say it", echo),
                SlashCommand("bare", "", "just do it", bare),
                SlashCommand("broken", "", "fail", broken),
            ],
            restore_prompt=lambda: terminal.typed.append(b"\n"),
            stdout_fd=terminal.fd,
            relay=_relay(),
        )

        async def run(text: str) -> list[str]:
            await runner.execute(text)
            return terminal.lines()

        return run

    @pytest.mark.parametrize(
        ("text", "args"),
        [
            ("/echo", ""), ("/echo  a  b ", "a  b"), ("/echo　日本", "日本"),
        ],
    )
    async def test_shows_each_line_and_asks_for_a_prompt(
        self, run: Shown, terminal: Terminal, received: list[str],
        text: str, args: str,
    ) -> None:
        assert await run(text) == [f"● got {args}", "● twice"]
        assert received == [args]
        assert terminal.typed == [b"\n"]

    @pytest.mark.parametrize(
        ("text", "name"), [("/var/log を見て", "/var/log"), ("/", "/")],
    )
    async def test_unknown_command(
        self, run: Shown, terminal: Terminal, received: list[str],
        text: str, name: str,
    ) -> None:
        assert await run(text) == [
            f"! unknown command: {name} "
            "(see /help, or start with a space to ask the agent)",
        ]
        assert received == []
        assert terminal.typed == [b"\n"]

    async def test_argument_for_a_command_without_one(
        self, run: Shown, received: list[str],
    ) -> None:
        assert await run("/bare x") == ["! /bare takes no argument"]
        assert received == []

    async def test_ctrl_c(self, terminal: Terminal) -> None:
        async def wait(_args: str) -> str:
            await asyncio.Event().wait()
            return "never"

        runner = SlashCommandRunner(
            [SlashCommand("wait", "", "wait", wait)],
            restore_prompt=lambda: terminal.typed.append(b"\n"),
            stdout_fd=terminal.fd,
            relay=_relay(),
        )
        task = asyncio.create_task(runner.execute("/wait"))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert terminal.typed == [b"\n"]
        os.close(terminal.fd)
        shown = os.read(terminal._read_fd, 4096).decode()
        terminal.fd = -1
        assert shown.endswith("\r\x1b[32m● \x1b[90minterrupted\x1b[0m")

    async def test_prompt_comes_back_after_a_failure(
        self, run: Shown, terminal: Terminal,
    ) -> None:
        with pytest.raises(RuntimeError):
            await run("/broken")
        assert terminal.typed == [b"\n"]


class TestBuiltinCommands:
    @pytest.fixture
    def config(self) -> ExpectoConfig:
        return ExpectoConfig(
            model="old", openai_api_key="sk-test", model_context_window=1000,
            skills_dir="/skills",
        )

    @pytest.fixture
    def llm(self, config: ExpectoConfig) -> LLMClient:
        return LLMClient(config)

    @pytest.fixture
    def judge(self, config: ExpectoConfig) -> Judge:
        return Judge(config, openai.AsyncOpenAI(api_key="sk-test"))

    @pytest.fixture
    def run(
        self, terminal: Terminal, config: ExpectoConfig, llm: LLMClient, judge: Judge,
    ) -> Shown:
        runner = SlashCommandRunner(
            builtin_commands(config, llm, judge, mcp=None, skills=[]),
            restore_prompt=lambda: terminal.typed.append(b"\n"),
            stdout_fd=terminal.fd,
            relay=_relay(),
        )

        async def run(text: str) -> list[str]:
            await runner.execute(text)
            return terminal.lines()

        return run

    @pytest.mark.parametrize(
        ("text", "shown", "after"),
        [
            ("/model", "● model: old", "old"),
            ("/model new", "● model: old -> new", "new"),
            ("/model a b", "! /model takes one name, got 'a b'", "old"),
        ],
    )
    async def test_model(
        self, run: Shown, config: ExpectoConfig, text: str, shown: str, after: str,
    ) -> None:
        assert await run(text) == [shown]
        assert config.model == after

    @pytest.mark.parametrize(
        ("text", "shown", "after"),
        [
            ("/effort", "● effort: low (choices: none, ", "low"),
            ("/effort high", "● effort: low -> high", "high"),
            ("/effort default", "● effort: low -> default", None),
            ("/effort huge", "! effort must be one of none, ", "low"),
        ],
    )
    async def test_effort(
        self, run: Shown, config: ExpectoConfig,
        text: str, shown: str, after: str | None,
    ) -> None:
        config.openai_reasoning_effort = "low"
        (line,) = await run(text)
        assert line.startswith(shown)
        assert config.openai_reasoning_effort == after
        assert config.judge_reasoning_effort == "none"

    async def test_help_lists_every_command(self, run: Shown) -> None:
        assert await run("/help") == [
            "● /model [name]: show or change the model",
            "● /effort [level]: show or change the reasoning effort",
            "● /usage: show the tokens used in this session",
            "● /context: show how full the context window is",
            "● /compact: summarize the conversation to free space",
            "● /clear: forget the conversation and start a new one",
            "● /dump agent|judge [path]: save what is sent to the LLM as JSON",
            "● /mcps: list the MCP tools",
            "● /skills: list the skills",
            "● /help: list the commands",
        ]

    async def test_usage(self, run: Shown, llm: LLMClient, judge: Judge) -> None:
        llm.usage["old"] = TokenUsage(input=50, cached=40, output=9, reasoning=4)
        llm.usage["new"] = TokenUsage(input=5, output=1)
        judge.usage["old"] = TokenUsage(input=7, output=2)
        assert await run("/usage") == [
            "● agent (old): input 50 tokens (cached 40), output 9 tokens (reasoning 4)",
            "● agent (new): input 5 tokens, output 1 tokens",
            "● risk judge (old): input 7 tokens, output 2 tokens",
        ]

    async def test_usage_before_any(self, run: Shown) -> None:
        assert await run("/usage") == ["● no token usage reported yet"]

    async def test_context(self, run: Shown, llm: LLMClient) -> None:
        llm._last_prompt_tokens = 250
        assert await run("/context") == [
            "● context: 250 of 1000 tokens (25%), compacted at 75%",
        ]

    async def test_context_before_the_first_answer(self, run: Shown) -> None:
        (line,) = await run("/context")
        assert line.startswith("● context: about ")

    async def test_compact(
        self, run: Shown, llm: LLMClient, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def fake_compact() -> None:
            llm._pending_summary = HandoffSummary(
                environment="", activities="", notes="",
            )
            llm._reset_history()

        monkeypatch.setattr(llm, "_compact", fake_compact)
        llm._messages.append({"role": "user", "content": "old"})
        llm._last_prompt_tokens = 9000
        (line,) = await run("/compact")
        assert line.startswith("● compacted the conversation: 9000 -> about ")

    async def test_compact_without_a_conversation(self, run: Shown) -> None:
        assert await run("/compact") == ["● nothing to compact yet"]

    async def test_clear(self, run: Shown, llm: LLMClient, judge: Judge) -> None:
        llm._messages.append({"role": "user", "content": "old"})
        llm.usage["old"] = TokenUsage(input=7)
        judge.record_goal("old")
        assert await run("/clear") == ["● cleared the conversation"]
        assert len(llm._messages) == 1
        assert judge._events == []
        assert llm.usage == {"old": TokenUsage(input=7)}

    @pytest.mark.parametrize("role", ["agent", "judge"])
    async def test_dump(
        self, run: Shown, llm: LLMClient, judge: Judge, tmp_path: Path, role: str,
    ) -> None:
        llm._messages.append({"role": "user", "content": "日本"})
        judge._messages.append({"role": "user", "content": "日本"})
        path = tmp_path / "a b.json"
        assert await run(f"/dump {role}  {path}") == [
            f"● saved the context of the {role} (2 messages) to {path}",
        ]
        text = path.read_text(encoding="utf-8")
        assert "日本" in text
        assert json.loads(text) == (llm if role == "agent" else judge).request()
        assert path.stat().st_mode & 0o777 == 0o600

    async def test_dump_without_a_path(
        self, run: Shown, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.chdir(tmp_path)
        (line,) = await run("/dump judge")
        (path,) = tmp_path.iterdir()
        assert re.fullmatch(r"expecto-judge-\d{8}-\d{6}\.json", path.name)
        assert line.endswith(f" to {path}")

    async def test_dump_keeps_an_existing_file(
        self, run: Shown, tmp_path: Path,
    ) -> None:
        path = tmp_path / "notes"
        path.write_text("mine")
        assert await run(f"/dump agent {path}") == [
            f"! cannot write {path}: File exists",
        ]
        assert path.read_text() == "mine"

    @pytest.mark.parametrize("args", ["", " worker", " /tmp/x.json"])
    async def test_dump_of_something_else(self, run: Shown, args: str) -> None:
        assert await run(f"/dump{args}") == ["! /dump takes agent or judge, and optionally a path"]

    async def test_mcps_without_a_server(self, run: Shown) -> None:
        assert await run("/mcps") == [
            "● no MCP servers (add [mcp.<name>] to config.toml)",
        ]

    async def test_skills_without_one(self, run: Shown) -> None:
        assert await run("/skills") == ["● no skills (add <name>/SKILL.md in /skills)"]

    async def test_mcps(
        self, config: ExpectoConfig, llm: LLMClient, judge: Judge,
    ) -> None:
        manager = MCPManager()
        for name in ("dead", "docs", "empty"):
            config.mcp_servers.append(MCPServerConfig(name=name, type="stdio"))
        manager.failures["dead"] = "connection timed out"
        for tool, description in (
            ("search", "Search\n\n  the \x1b[31mdocs"), ("get", "x" * 101), ("bare", ""),
        ):
            manager.tools.append(MCPTool(
                server="docs", tool=tool, description=description, input_schema={},
            ))
        commands = {
            c.name: c for c in builtin_commands(config, llm, judge, manager, skills=[])
        }
        assert (await commands["mcps"].run("")).splitlines() == [
            "dead: not available (connection timed out)",
            "docs.search: Search the [31mdocs",
            f"docs.get: {'x' * 100}...",
            "docs.bare",
            "empty: no tools",
        ]

    async def test_skills(
        self, config: ExpectoConfig, llm: LLMClient, judge: Judge,
    ) -> None:
        skills = [
            Skill(name=name, description=f"Use {name}", path="/", body="")
            for name in ("bgp", "junos")
        ]
        commands = {
            c.name: c for c in builtin_commands(config, llm, judge, None, skills)
        }
        assert await commands["skills"].run("") == "bgp: Use bgp\njunos: Use junos"

    async def test_skills_from_mcp_servers(
        self, config: ExpectoConfig, llm: LLMClient, judge: Judge,
    ) -> None:
        manager = MCPManager()
        manager.skills.append(skill_entry("refunds"))
        commands = {
            c.name: c for c in builtin_commands(config, llm, judge, manager, skills=[])
        }
        assert await commands["skills"].run("") == "mcp:docs:refunds: Use it"
