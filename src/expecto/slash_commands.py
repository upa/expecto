"""Commands to expecto itself, typed into the query line as "/name [args]"."""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from expecto.config import REASONING_EFFORT_LEVELS, ReasoningEffortLevel
from expecto.skills import SKILL_FILE
from expecto.style import Mark, fresh_line, one_line, show, spinner

if TYPE_CHECKING:
    from expecto.config import ExpectoConfig
    from expecto.io_relay import IORelay
    from expecto.judge import Judge
    from expecto.llm_client import LLMClient, TokenUsage
    from expecto.mcp_client import MCPManager
    from expecto.skills import Skill

# The /effort argument for the model's own default, which config.toml
# writes as an empty string.
_DEFAULT_EFFORT = "default"

# The most characters of a description in the lists of tools and skills.
_DESCRIPTION_MAX_CHARS = 100

_COMMAND_LINE = re.compile(r"/(?P<name>\S*)\s*(?P<args>.*)")


def is_slash_command(text: str) -> bool:
    """Whether the text of the query line is a command to expecto rather
    than a query to the agent."""
    return text.startswith("/")


@dataclass(frozen=True)
class SlashCommand:
    name: str
    args: str  # as shown by /help; empty: takes none
    summary: str
    # Takes the text after the name and returns the lines to show.
    run: Callable[[str], Awaitable[str]]


class SlashCommandError(Exception):
    """A command that cannot run as typed; the message is for the user."""


class SlashCommandRunner:
    def __init__(
        self,
        commands: list[SlashCommand],
        restore_prompt: Callable[[], None],
        stdout_fd: int,
        relay: IORelay,
    ) -> None:
        self._commands: dict[str, SlashCommand] = {c.name: c for c in commands}
        self._restore_prompt = restore_prompt
        self._stdout_fd = stdout_fd
        self._relay = relay

    async def execute(self, text: str) -> None:
        """Run one command and show its result. Runs as the relay's
        execution task, like a query."""
        try:
            try:
                with self._relay.pty_held():
                    async with spinner(self._stdout_fd):
                        mark, message = Mark.NOTICE, await self._run(text)
            except SlashCommandError as exc:
                mark, message = Mark.PROBLEM, str(exc)
            show(self._stdout_fd, mark, message)
        except asyncio.CancelledError:
            show(
                self._stdout_fd, Mark.NOTICE, "interrupted",
                start=fresh_line(self._stdout_fd),
            )
            raise
        finally:
            self._restore_prompt()

    async def _run(self, text: str) -> str:
        match = _COMMAND_LINE.fullmatch(text.strip())
        assert match is not None, "not a slash command"
        name, args = match["name"], match["args"]
        command = self._commands.get(name)
        if command is None:
            raise SlashCommandError(
                f"unknown command: /{name} "
                "(see /help, or start with a space to ask the agent)",
            )
        if args and not command.args:
            raise SlashCommandError(f"/{name} takes no argument")
        return await command.run(args)


def builtin_commands(
    config: ExpectoConfig,
    llm: LLMClient,
    judge: Judge,
    mcp: MCPManager | None,
    skills: list[Skill],
) -> list[SlashCommand]:
    async def model(args: str) -> str:
        old = config.model
        if not args:
            return f"model: {old}"
        if len(args.split()) > 1:
            raise SlashCommandError(f"/model takes one name, got {args!r}")
        config.model = args
        return f"model: {old} -> {args}"

    async def effort(args: str) -> str:
        old = config.openai_reasoning_effort or _DEFAULT_EFFORT
        choices = ", ".join([*REASONING_EFFORT_LEVELS, _DEFAULT_EFFORT])
        if not args:
            return f"effort: {old} (choices: {choices})"
        if args == _DEFAULT_EFFORT:
            config.openai_reasoning_effort = None
        elif args in REASONING_EFFORT_LEVELS:
            config.openai_reasoning_effort = cast("ReasoningEffortLevel", args)
        else:
            raise SlashCommandError(
                f"effort must be one of {choices}; got {args!r}",
            )
        return f"effort: {old} -> {args}"

    async def usage(_args: str) -> str:
        lines = [
            f"{role} ({name}): {_format_usage(total)}"
            for role, totals in (("agent", llm.usage), ("risk judge", judge.usage))
            for name, total in totals.items()
        ]
        return "\n".join(lines) or "no token usage reported yet"

    async def context(_args: str) -> str:
        window, _ = config.context_window()
        percent = llm.context_tokens()[0] * 100 // window
        return (
            f"context: {_format_size(llm)} of {window} tokens ({percent}%), "
            f"compacted at {config.compact_thresh_percent}%"
        )

    async def compact(_args: str) -> str:
        before = _format_size(llm)
        if not await llm.compact():
            return "nothing to compact yet"
        return f"compacted the conversation: {before} -> {_format_size(llm)} tokens"

    async def clear(_args: str) -> str:
        llm.clear()
        judge.clear()
        return "cleared the conversation"

    async def dump(args: str) -> str:
        role, _, path = args.partition(" ")
        if role == "agent":
            request = llm.request()
        elif role == "judge":
            request = judge.request()
        else:
            raise SlashCommandError("/dump takes agent or judge, and optionally a path")
        name = path.strip() or time.strftime(f"expecto-{role}-%Y%m%d-%H%M%S.json")
        full_path = os.path.abspath(os.path.expanduser(name))
        text = json.dumps(request, ensure_ascii=False, indent=2) + "\n"
        try:
            # It may contain secrets that were on the screen.
            fd = os.open(full_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with open(fd, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError as exc:
            raise SlashCommandError(
                f"cannot write {full_path}: {exc.strerror}",
            ) from exc
        count = len(list(request["messages"]))
        return f"saved the context of the {role} ({count} messages) to {full_path}"

    async def mcps(_args: str) -> str:
        if mcp is None:
            return "no MCP servers (add [mcp.<name>] to config.toml)"
        lines: list[str] = []
        for server in config.mcp_servers:
            tools = [tool for tool in mcp.tools if tool.server == server.name]
            if server.name in mcp.failures:
                reason = _shorten(mcp.failures[server.name])
                lines.append(f"{server.name}: not available ({reason})")
            elif not tools:
                lines.append(f"{server.name}: no tools")
            for tool in tools:
                lines.append(_entry(f"{tool.server}.{tool.tool}", tool.description))
        return "\n".join(lines)

    async def list_skills(_args: str) -> str:
        available = [*skills, *(mcp.skills if mcp is not None else [])]
        if not available:
            return f"no skills (add <name>/{SKILL_FILE} in {config.skills_dir})"
        return "\n".join(_entry(s.name, s.description) for s in available)

    async def show_help(_args: str) -> str:
        return "\n".join(
            f"/{c.name}{' ' if c.args else ''}{c.args}: {c.summary}" for c in commands
        )

    commands = [
        SlashCommand("model", "[name]", "show or change the model", model),
        SlashCommand("effort", "[level]", "show or change the reasoning effort", effort),
        SlashCommand("usage", "", "show the tokens used in this session", usage),
        SlashCommand("context", "", "show how full the context window is", context),
        SlashCommand("compact", "", "summarize the conversation to free space", compact),
        SlashCommand("clear", "", "forget the conversation and start a new one", clear),
        SlashCommand(
            "dump", "agent|judge [path]", "save what is sent to the LLM as JSON", dump,
        ),
        SlashCommand("mcps", "", "list the MCP tools", mcps),
        SlashCommand("skills", "", "list the skills", list_skills),
        SlashCommand("help", "", "list the commands", show_help),
    ]
    return commands


def _shorten(text: str) -> str:
    return one_line(text, _DESCRIPTION_MAX_CHARS)


def _entry(name: str, description: str) -> str:
    return f"{name}: {_shorten(description)}" if description else name


def _format_size(llm: LLMClient) -> str:
    tokens, estimated = llm.context_tokens()
    return f"about {tokens}" if estimated else str(tokens)


def _format_usage(usage: TokenUsage) -> str:
    cached = f" (cached {usage.cached})" if usage.cached else ""
    reasoning = f" (reasoning {usage.reasoning})" if usage.reasoning else ""
    return (
        f"input {usage.input} tokens{cached}, "
        f"output {usage.output} tokens{reasoning}"
    )
