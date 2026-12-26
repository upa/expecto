from __future__ import annotations

import asyncio
import contextlib
import sys
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import unquote

from mcp import Client, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.stdio import get_default_environment, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.extensions.skills.client import SkillsClientExtension, SkillVerificationError
from mcp.shared._httpx_utils import create_mcp_http_client

from expecto.skills import MCP_SKILL_PREFIX, SKILL_FILE
from expecto.style import is_hidden, one_line

if TYPE_CHECKING:
    from typing import TextIO

    from mcp.client import Transport
    from mcp.extensions.skills.types import Skill as SkillEntry
    from openai.types.chat import ChatCompletionFunctionToolParam

    from expecto.config import MCPServerConfig

TOOL_NAME_PREFIX = "mcp"

_WARNING_MAX_CHARS = 200


def qualified_tool_name(server: str, tool: str) -> str:
    """The name an MCP tool is exposed to the LLM under.

    Namespaced by server so two servers offering the same tool name can
    coexist, and so a call's origin is readable in the log."""
    return f"{TOOL_NAME_PREFIX}__{server}__{tool}"


@dataclass(frozen=True)
class MCPTool:
    """One tool discovered on a connected MCP server."""

    server: str
    tool: str
    qualified_name: str
    description: str
    input_schema: dict[str, object]


@dataclass(frozen=True)
class MCPSkillRef:
    """Which skill of which server. The server and the URI identify it;
    the name is what the LLM and the user call it."""

    name: str
    server: str
    uri: str


@dataclass(frozen=True)
class MCPSkill:
    """A skill as its server describes it, without any file's content."""

    ref: MCPSkillRef
    entry: SkillEntry

    @property
    def name(self) -> str:
        return self.ref.name

    @property
    def description(self) -> str:
        return one_line(self.entry.description, len(self.entry.description))

    @property
    def files(self) -> dict[str, int]:
        """The sizes of the files other than SKILL.md, by path."""
        if self.entry.resources == "dynamic":
            return {}
        root = self.entry.uri.removesuffix(SKILL_FILE)
        return {
            unquote(resource.uri.removeprefix(root)): resource.size
            for resource in self.entry.resources
            if resource.uri != self.entry.uri
        }

    @property
    def content(self) -> frozenset[tuple[str, str]]:
        """The URI and digest of every file: equal means unchanged."""
        if self.entry.resources == "dynamic":
            return frozenset()
        return frozenset((r.uri, r.digest) for r in self.entry.resources)


class MCPSkillError(Exception):
    """A skill cannot be read. The message is for the LLM."""


class MCPSkillMismatchError(MCPSkillError):
    """A file is not what the skill's entry describes, for example because
    the skill has changed on the server since."""


def _skill_refs(server: str, entries: list[SkillEntry]) -> list[MCPSkillRef]:
    """Name a server's skills: "mcp:<server>:<skill>", or with the path, or
    else the whole URI, when several skills share the shorter name."""
    def path(entry: SkillEntry) -> str:
        return entry.uri.partition("://")[2].removesuffix(f"/{SKILL_FILE}")

    names = Counter(entry.name for entry in entries)
    paths = Counter(path(entry) for entry in entries)
    refs: list[MCPSkillRef] = []
    for entry in entries:
        name = entry.uri
        if names[entry.name] == 1:
            name = entry.name
        elif paths[path(entry)] == 1:
            name = path(entry)
        refs.append(
            MCPSkillRef(f"{MCP_SKILL_PREFIX}{server}:{name}", server, entry.uri),
        )
    return refs


def _unusable_reason(entry: SkillEntry) -> str | None:
    if entry.resources == "dynamic":
        return "its files have no digests to verify"
    if any(is_hidden(ch) or ch.isspace() for ch in entry.uri):
        return "invalid URI"
    return None


class MCPManager:
    """Client side of the configured MCP servers (docs/MCP.md).

    Connects at session start, keeps every session open for the whole
    expecto session, and closes them all at the end. A server that fails
    to connect is reported and dropped: an unreachable side service must
    never stop the user from getting a shell."""

    def __init__(
        self, errlog: TextIO | None = None, connect_timeout_ms: int = 10000,
    ) -> None:
        # A stdio server's stderr goes to expecto's own stderr, i.e. the
        # user's terminal, so its diagnostics are visible rather than lost.
        self._errlog = errlog if errlog is not None else sys.stderr
        self._connect_timeout_ms = connect_timeout_ms
        self._stack = contextlib.AsyncExitStack()
        self._clients: dict[str, Client] = {}
        self._tools: list[MCPTool] = []
        # Why each server that could not be used failed, by name.
        self.failures: dict[str, str] = {}
        # The servers that provide skills, even if they list none.
        self.skill_servers: list[str] = []
        self._skills: list[MCPSkill] = []

    @property
    def tools(self) -> list[MCPTool]:
        return self._tools

    @property
    def skills(self) -> list[MCPSkill]:
        return self._skills

    async def connect(self, servers: list[MCPServerConfig]) -> list[str]:
        """Connect to every configured server and collect their tools and
        skills.

        Returns a warning message per server or skill that could not be
        used; those are simply left out."""
        warnings: list[str] = []
        for server in servers:
            deadline = (
                asyncio.get_running_loop().time() + self._connect_timeout_ms / 1000
            )
            try:
                async with asyncio.timeout_at(deadline):
                    await self._connect_one(server)
            except Exception as exc:  # noqa: BLE001 - any failure drops one server
                reason = _describe_error(exc)
                self.failures[server.name] = reason
                warnings.append(f"mcp.{server.name}: {reason}; server not available")
                continue
            try:
                async with asyncio.timeout_at(deadline):
                    warnings.extend(await self._list_skills(server.name))
            except Exception as exc:  # noqa: BLE001 - the tools remain usable
                reason = one_line(_describe_error(exc), _WARNING_MAX_CHARS)
                warnings.append(f"mcp.{server.name}: {reason}; skills not available")
        return warnings

    async def _connect_one(self, server: MCPServerConfig) -> None:
        # A connection that fails is unwound here. The SDK's transports report
        # a failure by cancelling this task, and only leaving their contexts
        # turns that back into the error.
        async with contextlib.AsyncExitStack() as stack:
            transport = await self._open_transport(server, stack)
            client = await stack.enter_async_context(
                Client(transport, extensions=[SkillsClientExtension()]),
            )
            result = await client.list_tools()
            self._stack.push_async_exit(stack.pop_all())
        self._clients[server.name] = client
        for tool in result.tools:
            self._tools.append(
                MCPTool(
                    server=server.name,
                    tool=tool.name,
                    qualified_name=qualified_tool_name(server.name, tool.name),
                    description=tool.description or "",
                    input_schema=dict(tool.input_schema),
                ),
            )

    async def _list_skills(self, server: str) -> list[str]:
        """Collect the server's skills, if it provides any. Returns a
        warning per skill left out."""
        client = self._clients[server]
        extensions = client.server_capabilities.extensions or {}
        if SkillsClientExtension.identifier not in extensions:
            return []
        self.skill_servers.append(server)
        warnings: list[str] = []
        entries: list[SkillEntry] = []
        listed = await client.extension(SkillsClientExtension).list_skills()
        for entry in listed.skills:
            reason = _unusable_reason(entry)
            if reason is None:
                entries.append(entry)
            else:
                uri = one_line(entry.uri, _WARNING_MAX_CHARS)
                warnings.append(f"mcp.{server}: skill {uri}: {reason}; skipped")
        for ref, entry in zip(_skill_refs(server, entries), entries, strict=True):
            self._skills.append(MCPSkill(ref, entry))
        return warnings

    async def _open_transport(
        self, server: MCPServerConfig, stack: contextlib.AsyncExitStack[bool | None],
    ) -> Transport:
        if server.type == "stdio":
            # The child inherits the SDK's minimal environment (PATH, HOME,
            # ...) plus whatever the user declared — not expecto's own
            # environment, which holds OPENAI_API_KEY.
            params = StdioServerParameters(
                command=server.command,
                args=server.args,
                env={**get_default_environment(), **server.env},
            )
            return stdio_client(params, errlog=self._errlog)

        headers = (
            {"Authorization": f"Bearer {server.token}"} if server.token else None
        )
        if server.type == "sse":
            return sse_client(server.url, headers=headers)

        # streamable-http takes headers via a pre-configured HTTP client,
        # whose lifecycle is then ours to manage.
        http_client = await stack.enter_async_context(
            create_mcp_http_client(headers=headers),
        )
        return streamable_http_client(server.url, http_client=http_client)

    def tool_defs(self) -> list[ChatCompletionFunctionToolParam]:
        """The discovered tools as Chat Completions function tools.

        The server's own input schema is passed through without `strict`:
        arbitrary MCP schemas do not meet strict mode's requirements, and
        the server validates its arguments anyway (docs/MCP.md §3)."""
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.qualified_name,
                    "description": (
                        f"[MCP server {tool.server}] {tool.description}"
                        if tool.description
                        else f"Tool {tool.tool} on MCP server {tool.server}"
                    ),
                    "parameters": tool.input_schema,
                },
            }
            for tool in self._tools
        ]

    def find(self, qualified_name: str) -> MCPTool | None:
        for tool in self._tools:
            if tool.qualified_name == qualified_name:
                return tool
        return None

    async def call(self, qualified_name: str, arguments: dict[str, object]) -> str:
        """Call one tool and render its result as tool-output text.

        A tool that reports failure comes back as text starting with
        "Error:" rather than an exception: like a declined command, a
        failure is information for the LLM, not an abort."""
        tool = self.find(qualified_name)
        if tool is None:
            return f"Error: unknown MCP tool: {qualified_name}"
        client = self._clients.get(tool.server)
        if client is None:
            return f"Error: MCP server {tool.server} is not connected"
        try:
            result = await client.call_tool(tool.tool, arguments)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - reported to the LLM, never fatal
            return f"Error: {_describe_error(exc)}"
        return _render_result(result)

    def find_skill(self, name: str) -> MCPSkillRef | None:
        """The skill of that name, or "mcp:<server>:<URI>" for one that
        the server may not list."""
        for skill in self._skills:
            if skill.name == name:
                return skill.ref
        for server in self.skill_servers:
            uri = name.removeprefix(f"{MCP_SKILL_PREFIX}{server}:")
            if uri == name or "://" not in uri or any(map(is_hidden, uri)):
                continue
            for skill in self._skills:
                if (skill.ref.server, skill.ref.uri) == (server, uri):
                    return skill.ref
            return MCPSkillRef(name, server, uri)
        return None

    async def get_skill(self, ref: MCPSkillRef) -> MCPSkill:
        """The skill's current entry. Raises MCPSkillError."""
        try:
            skills = self._clients[ref.server].extension(SkillsClientExtension)
            entry = (await skills.get_skill(ref.uri)).skill
        except Exception as exc:  # noqa: BLE001 - reported to the LLM, never fatal
            raise MCPSkillError(
                f"cannot load skill {ref.name}: {_describe_error(exc)}",
            ) from exc
        reason = _unusable_reason(entry)
        if reason is not None:
            raise MCPSkillError(f"cannot load skill {ref.name}: {reason}")
        return MCPSkill(ref, entry)

    async def read_skill_file(self, skill: MCPSkill, path: str = SKILL_FILE) -> str:
        """Fetch one file of the skill and verify it against the entry.

        Raises MCPSkillMismatchError when they differ, also for a file that
        the entry does not list, and MCPSkillError for any other failure."""
        try:
            skills = self._clients[skill.ref.server].extension(SkillsClientExtension)
            return (await skills.read_file(skill.entry, path)).text
        except Exception as exc:  # noqa: BLE001 - reported to the LLM, never fatal
            message = f"cannot read {path!r} from skill {skill.name}: "
            if isinstance(exc, SkillVerificationError):
                files = ", ".join(skill.files) or "(none)"
                raise MCPSkillMismatchError(
                    f"{message}{exc}. Files bundled with this skill: {files}. The "
                    "skill may have changed on the server; to get the current one, "
                    "load it again with an empty file",
                ) from exc
            raise MCPSkillError(message + _describe_error(exc)) from exc

    async def aclose(self) -> None:
        """Close every session and transport (stdio children are stopped).

        Must run in the task that opened them: the SDK's transports are
        anyio cancel scopes (docs/MCP.md §2)."""
        self._clients.clear()
        self._tools.clear()
        self.skill_servers.clear()
        self._skills.clear()
        with contextlib.suppress(Exception):
            await self._stack.aclose()


def _render_result(result: object) -> str:
    """Render a CallToolResult as the text handed back to the LLM.

    Text blocks are joined; anything else becomes a placeholder, since a
    tool message can only carry text."""
    content = getattr(result, "content", None)
    parts: list[str] = []
    for block in content or []:
        text = getattr(block, "text", None)
        if text is not None:
            parts.append(text)
        else:
            parts.append(f"[non-text content omitted: {getattr(block, 'type', '?')}]")
    rendered = "\n".join(parts).strip() or "(the tool returned no content)"
    if getattr(result, "is_error", False):
        return f"Error: {rendered}"
    return rendered


def _describe_error(exc: BaseException) -> str:
    while isinstance(exc, BaseExceptionGroup):  # raised by the SDK's transports
        exc = exc.exceptions[0]
    if isinstance(exc, TimeoutError):
        return "connection timed out"
    text = str(exc).strip()
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__
