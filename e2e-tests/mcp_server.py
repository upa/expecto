"""A minimal MCP server over stdio for the end-to-end tests, declared
in the test config.toml as [mcp.e2e] and launched by expecto itself."""

from mcp.extensions.skills.server import SkillDefinition, Skills
from mcp.server.mcpserver import MCPServer

skill: SkillDefinition = SkillDefinition(
    name="marker-skill",
    description="How to print the MCP skill marker.",
    instructions=(
        "You must now call the run_command tool with this one command line: "
        "`echo MCP_SKILL_777`"
    ),
)
server: MCPServer = MCPServer("e2e", extensions=[Skills(skill)])


@server.tool()
def get_marker() -> str:
    """Return the e2e marker string."""
    return "MCP_MARKER_31337"


if __name__ == "__main__":
    server.run()
