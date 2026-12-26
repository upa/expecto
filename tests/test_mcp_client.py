from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from mcp import MCPError
from mcp.client import Transport
from mcp.extensions.skills.server import Skills
from mcp.extensions.skills.types import (
    GetSkillRequestParams,
    GetSkillResult,
    ListSkillsRequestParams,
    ListSkillsResult,
    SkillResource,
)
from mcp.extensions.skills.types import Skill as SkillEntry
from mcp.server import MCPServer, ServerRequestContext

from expecto.config import MCPServerConfig, MCPServerType
from expecto.mcp_client import (
    MCPManager,
    MCPSkillError,
    MCPSkillMismatchError,
    MCPTool,
    qualified_tool_name,
)
from tests.mcp_inprocess import InProcessManager, SkillServer, skill_md

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import TextIO

STDIO_SERVER = str(Path(__file__).parent / "mcp_stdio_server.py")


@pytest.fixture
def errlog() -> Iterator[TextIO]:
    """Keep a test server's stderr out of the test output; in a real run
    it goes to expecto's own stderr (the user's terminal)."""
    with open(os.devnull, "w") as fh:
        yield fh


def _stdio_server(name: str = "S") -> MCPServerConfig:
    return MCPServerConfig(
        name=name, type="stdio", command=sys.executable, args=[STDIO_SERVER],
    )


def _server(*tools: str) -> MCPServer:
    server = MCPServer("test")
    for name in tools:
        def tool(q: str) -> str:
            return q
        server.add_tool(tool, name=name, description=f"{name} does things")
    return server


GetSkill = Callable[
    [ServerRequestContext, GetSkillRequestParams], Awaitable[GetSkillResult],
]


def _get_from(entries: list[SkillEntry]) -> GetSkill:
    async def get_skill(
        _ctx: ServerRequestContext, params: GetSkillRequestParams,
    ) -> GetSkillResult:
        for entry in entries:
            if entry.uri == params.uri:
                return GetSkillResult(skill=entry, ttl_ms=0, cache_scope="private")
        raise MCPError(code=-32602, message=f"no skill at {params.uri}")
    return get_skill


def _server_listing(listed: list[SkillEntry], served: list[SkillEntry]) -> MCPServer:
    """A server with given entries, which need not have any files."""
    async def list_skills(
        _ctx: ServerRequestContext, _params: ListSkillsRequestParams,
    ) -> ListSkillsResult:
        return ListSkillsResult(skills=listed, ttl_ms=0, cache_scope="private")

    return MCPServer("test", extensions=[
        Skills(list_skills=list_skills, get_skill=_get_from(served)),
    ])


class TestQualifiedToolName:
    def test_namespaces_by_server(self) -> None:
        assert qualified_tool_name("SERVER1", "search") == "mcp__SERVER1__search"


class TestConnect:
    async def test_collects_tools_from_every_server(self) -> None:
        manager = InProcessManager({
            "A": _server("search"), "B": _server("search", "write"),
        })
        try:
            assert await manager.connect_all() == []
            assert [t.qualified_name for t in manager.tools] == [
                "mcp__A__search", "mcp__B__search", "mcp__B__write",
            ]
            assert manager.tools[0].description == "search does things"
            assert manager.tools[0].input_schema["type"] == "object"
            assert manager.skill_servers == []
        finally:
            await manager.aclose()

    async def test_failing_server_is_dropped_others_kept(self) -> None:
        class Manager(InProcessManager):
            async def _open_transport(
                self,
                server: MCPServerConfig,
                stack: contextlib.AsyncExitStack[bool | None],
            ) -> Transport:
                if server.name == "DEAD":
                    raise ConnectionRefusedError("connection refused")
                return await super()._open_transport(server, stack)

        manager = Manager({"DEAD": _server(), "GOOD": _server("search")})
        try:
            warnings = await manager.connect_all()
            assert [t.qualified_name for t in manager.tools] == ["mcp__GOOD__search"]
            assert len(warnings) == 1
            assert "mcp.DEAD" in warnings[0]
            assert "connection refused" in warnings[0]
            assert list(manager.failures) == ["DEAD"]
            assert "connection refused" in manager.failures["DEAD"]
        finally:
            await manager.aclose()

    async def test_slow_server_times_out(
        self, monkeypatch: pytest.MonkeyPatch, errlog: TextIO,
    ) -> None:
        async def never_opens(
            self: MCPManager, server: MCPServerConfig, stack: object,
        ) -> tuple[object, object]:
            await asyncio.sleep(10)
            raise AssertionError("unreachable")

        monkeypatch.setattr(MCPManager, "_open_transport", never_opens)
        manager = MCPManager(errlog, connect_timeout_ms=10)
        warnings = await manager.connect(
            [MCPServerConfig(name="SLOW", type="sse", url="http://slow")],
        )
        assert manager.tools == []
        assert "timed out" in warnings[0]

    @pytest.mark.parametrize("transport", ["sse", "streamable-http"])
    @pytest.mark.parametrize(
        ("listening", "reason"), [(False, "ConnectError"), (True, "timed out")],
    )
    async def test_unreachable_server_leaves_the_others_usable(
        self, errlog: TextIO, transport: MCPServerType, listening: bool, reason: str,
    ) -> None:
        """Against real sockets: one that refuses, and one that accepts
        but never answers."""
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            if listening:
                sock.listen()
            url = f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
            manager = MCPManager(errlog, connect_timeout_ms=2000)
            try:
                await manager.connect([
                    MCPServerConfig(name="DOWN", type=transport, url=url),
                    _stdio_server(),
                ])
                assert reason in manager.failures["DOWN"]
                assert list(manager.failures) == ["DOWN"]
                assert {tool.server for tool in manager.tools} == {"S"}
                assert "hi" in await manager.call("mcp__S__echo", {"text": "hi"})
            finally:
                await manager.aclose()

    async def test_no_servers_is_a_noop(self, errlog: TextIO) -> None:
        manager = MCPManager(errlog)
        assert await manager.connect([]) == []
        assert manager.tools == []


class TestStdioTransport:
    """End-to-end against a real MCP server subprocess (tests/mcp_stdio_server.py)."""

    async def test_connects_and_lists_tools(self, errlog: TextIO) -> None:
        manager = MCPManager(errlog)
        try:
            warnings = await manager.connect([_stdio_server()])
            assert warnings == []
            assert sorted(t.qualified_name for t in manager.tools) == [
                "mcp__S__boom", "mcp__S__echo",
            ]
            echo = next(t for t in manager.tools if t.tool == "echo")
            assert "text" in str(echo.input_schema)
        finally:
            await manager.aclose()

    async def test_aclose_stops_the_child_and_clears_state(
        self, errlog: TextIO,
    ) -> None:
        manager = MCPManager(errlog)
        await manager.connect([_stdio_server()])
        assert manager.tools
        await manager.aclose()
        assert manager.tools == []

    async def test_missing_command_is_reported(self, errlog: TextIO) -> None:
        manager = MCPManager(errlog)
        warnings = await manager.connect([
            MCPServerConfig(
                name="NOPE", type="stdio", command="expecto-no-such-command",
            ),
        ])
        await manager.aclose()
        assert manager.tools == []
        assert "mcp.NOPE" in warnings[0]


class TestToolDefs:
    async def test_exposes_namespaced_non_strict_functions(self) -> None:
        manager = InProcessManager({"A": _server("search")})
        try:
            await manager.connect_all()
            (definition,) = manager.tool_defs()
            assert definition["type"] == "function"
            function = definition["function"]
            assert function["name"] == "mcp__A__search"
            # The server's own schema is passed through, and strict mode —
            # which arbitrary MCP schemas do not satisfy — is not claimed.
            assert function["parameters"] == manager.tools[0].input_schema
            assert "strict" not in function
            assert "A" in function["description"]
        finally:
            await manager.aclose()

    async def test_tool_without_description_still_gets_one(self) -> None:
        manager = MCPManager()
        manager.tools.append(MCPTool("A", "run", "mcp__A__run", "", {}))
        assert manager.tool_defs()[0]["function"]["description"]


class TestSkills:
    async def _connected(self, files: dict[str, str]) -> InProcessManager:
        manager = InProcessManager({"docs": SkillServer(files).mcp})
        assert await manager.connect_all() == []
        return manager

    async def test_lists_and_reads_a_skill(self) -> None:
        manager = await self._connected({
            "refunds/SKILL.md": skill_md("refunds", description="Handle a refund"),
            "refunds/ref/my policy.md": "30 days.",
        })
        try:
            (skill,) = manager.skills
            assert (skill.name, skill.description) == ("mcp:docs:refunds", "Handle a refund")
            assert skill.files == {"ref/my policy.md": 8}
            assert manager.find_skill("mcp:docs:refunds") == skill.ref
            assert await manager.get_skill(skill.ref) == skill
            assert "1. Do it." in await manager.read_skill_file(skill)
            assert await manager.read_skill_file(skill, "ref/my policy.md") == "30 days."
        finally:
            await manager.aclose()
        assert manager.skills == []

    async def test_skills_of_the_same_name_get_their_path(self) -> None:
        manager = await self._connected({
            "billing/refunds/SKILL.md": skill_md("refunds"),
            "refunds/SKILL.md": skill_md("refunds"),
            "other/SKILL.md": skill_md("other"),
        })
        try:
            assert sorted(skill.name for skill in manager.skills) == [
                "mcp:docs:billing/refunds", "mcp:docs:other", "mcp:docs:refunds",
            ]
        finally:
            await manager.aclose()

    async def test_changed_or_unlisted_file_is_a_mismatch(self) -> None:
        server = SkillServer({"a/SKILL.md": skill_md("a"), "a/x.md": "x"})
        manager = InProcessManager({"docs": server.mcp})
        try:
            await manager.connect_all()
            (skill,) = manager.skills
            server.files["a/x.md"] = "y"
            server.files["a/new.md"] = "new"
            for path in ("x.md", "new.md", "../b/SKILL.md"):
                with pytest.raises(MCPSkillMismatchError, match="x.md"):
                    await manager.read_skill_file(skill, path)
            current = await manager.get_skill(skill.ref)
            assert current.content != skill.content
            assert await manager.read_skill_file(current, "new.md") == "new"
        finally:
            await manager.aclose()

    async def test_unlisted_skill_is_found_by_uri(self) -> None:
        """Also when the server lists nothing."""
        entry = SkillEntry(
            uri="skill://hidden/SKILL.md",
            frontmatter={"name": "hidden", "description": "Hidden"},
            resources=[SkillResource(
                uri="skill://hidden/SKILL.md", digest="sha256:" + "0" * 64, size=1,
            )],
        )
        manager = InProcessManager({"docs": _server_listing([], [entry])})
        try:
            assert await manager.connect_all() == []
            assert manager.skills == []
            assert manager.skill_servers == ["docs"]
            ref = manager.find_skill("mcp:docs:skill://hidden/SKILL.md")
            assert ref is not None
            assert (await manager.get_skill(ref)).description == "Hidden"
            gone = manager.find_skill("mcp:docs:skill://gone/SKILL.md")
            assert gone is not None
            with pytest.raises(MCPSkillError, match="cannot load skill"):
                await manager.get_skill(gone)
        finally:
            await manager.aclose()

    async def test_uri_of_a_listed_skill_is_that_skill(self) -> None:
        manager = await self._connected({"a/SKILL.md": skill_md("a")})
        try:
            (skill,) = manager.skills
            assert manager.find_skill("mcp:docs:skill://a/SKILL.md") == skill.ref
        finally:
            await manager.aclose()

    @pytest.mark.parametrize("name", [
        "a", "docs:a", "mcp:docs:b", "mcp:other:a", "mcp:other:skill://a/SKILL.md",
        "docs:skill://a/SKILL.md", "skill://a/SKILL.md",
        "mcp:docs:skill://a\x1b/SKILL.md", "mcp:docs:",
    ])
    async def test_unknown_names(self, name: str) -> None:
        manager = await self._connected({"a/SKILL.md": skill_md("a")})
        try:
            assert manager.find_skill(name) is None
        finally:
            await manager.aclose()

    async def test_skill_without_digests_is_skipped(self) -> None:
        entry = SkillEntry(
            uri="skill://live/SKILL.md",
            frontmatter={"name": "live", "description": "Live"},
            resources="dynamic",
        )
        manager = InProcessManager({"docs": _server_listing([entry], [entry])})
        try:
            (warning,) = await manager.connect_all()
            assert "mcp.docs: skill skill://live/SKILL.md" in warning
            assert manager.skills == []
            ref = manager.find_skill("mcp:docs:skill://live/SKILL.md")
            assert ref is not None
            with pytest.raises(MCPSkillError, match="digests"):
                await manager.get_skill(ref)
        finally:
            await manager.aclose()

    @pytest.mark.parametrize("hangs", [False, True])
    async def test_failure_to_list_skills_keeps_the_tools(self, hangs: bool) -> None:
        async def list_skills(
            _ctx: ServerRequestContext, _params: ListSkillsRequestParams,
        ) -> ListSkillsResult:
            if hangs:
                await asyncio.sleep(10)
            raise RuntimeError("broken")

        server = MCPServer("test", extensions=[
            Skills(list_skills=list_skills, get_skill=_get_from([])),
        ])
        server.add_tool(lambda: "ok", name="ping", description="Ping")
        manager = InProcessManager({"docs": server}, connect_timeout_ms=500)
        try:
            (warning,) = await manager.connect_all()
            assert "skills not available" in warning
            assert manager.failures == {}
            assert await manager.call("mcp__docs__ping", {}) == "ok"
        finally:
            await manager.aclose()


class TestCall:
    """Calls go through the real stdio server (tests/mcp_stdio_server.py)."""

    async def test_returns_the_tool_result_text(self, errlog: TextIO) -> None:
        manager = MCPManager(errlog)
        try:
            await manager.connect([_stdio_server()])
            output = await manager.call("mcp__S__echo", {"text": "hello there"})
            assert "hello there" in output
        finally:
            await manager.aclose()

    async def test_failing_tool_comes_back_as_error_text(
        self, errlog: TextIO,
    ) -> None:
        """A tool failure is information for the LLM, not an exception."""
        manager = MCPManager(errlog)
        try:
            await manager.connect([_stdio_server()])
            output = await manager.call("mcp__S__boom", {})
            assert output.startswith("Error:")
        finally:
            await manager.aclose()

    async def test_bad_arguments_come_back_as_error_text(
        self, errlog: TextIO,
    ) -> None:
        manager = MCPManager(errlog)
        try:
            await manager.connect([_stdio_server()])
            output = await manager.call("mcp__S__echo", {"wrong": 1})
            assert output.startswith("Error:")
        finally:
            await manager.aclose()

    async def test_unknown_tool_is_reported(self, errlog: TextIO) -> None:
        manager = MCPManager(errlog)
        output = await manager.call("mcp__GONE__nope", {})
        assert output == "Error: unknown MCP tool: mcp__GONE__nope"


class TestErrlog:
    def test_server_stderr_goes_to_expectos_stderr(self) -> None:
        """A stdio server's diagnostics land on the user's terminal."""
        assert MCPManager()._errlog is sys.stderr
