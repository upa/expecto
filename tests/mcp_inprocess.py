"""MCP servers that run inside the test process, with skills that a test
can change while they are connected."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, cast

from mcp.extensions.skills.catalog import SkillCatalog
from mcp.extensions.skills.server import Skills
from mcp.extensions.skills.types import Skill, SkillResource
from mcp.server import MCPServer, ServerRequestContext

from expecto.config import MCPServerConfig
from expecto.mcp_client import MCPManager, MCPSkill, MCPSkillRef

if TYPE_CHECKING:
    import contextlib

    from mcp.client import Transport


def skill_md(name: str, body: str = "1. Do it.", description: str = "Use it") -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n{body}\n"


def skill_entry(
    name: str = "refunds", files: dict[str, str] | None = None,
) -> MCPSkill:
    """A skill of the server "docs", described as SkillServer would. files
    are those other than SKILL.md, by path."""
    root = f"skill://{name}/"
    contents = {"SKILL.md": skill_md(name), **(files or {})}
    return MCPSkill(
        MCPSkillRef(f"mcp:docs:{name}", "docs", f"{root}SKILL.md"),
        Skill(
            uri=f"{root}SKILL.md",
            frontmatter={"name": name, "description": "Use it"},
            resources=[
                SkillResource(
                    uri=root + path,
                    digest="sha256:" + hashlib.sha256(text.encode()).hexdigest(),
                    size=len(text.encode()),
                )
                for path, text in contents.items()
            ],
        ),
    )


class SkillServer:
    """Serves the files, by path such as "refunds/SKILL.md"."""

    def __init__(self, files: dict[str, str]) -> None:
        self.files = files

        async def get_catalog(_ctx: ServerRequestContext) -> SkillCatalog:
            return SkillCatalog(dict(self.files))

        self.mcp = MCPServer("test", extensions=[Skills(get_catalog=get_catalog)])


class InProcessManager(MCPManager):
    def __init__(
        self, servers: dict[str, MCPServer], connect_timeout_ms: int = 5000,
    ) -> None:
        super().__init__(connect_timeout_ms=connect_timeout_ms)
        self._servers = servers

    async def _open_transport(
        self, server: MCPServerConfig, stack: contextlib.AsyncExitStack[bool | None],
    ) -> Transport:
        # The SDK's client takes a server in place of a transport.
        return cast("Transport", self._servers[server.name])

    async def connect_all(self) -> list[str]:
        return await self.connect([
            MCPServerConfig(name=name, type="sse", url="http://unused")
            for name in self._servers
        ])
