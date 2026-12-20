"""The stdio client pulls from the shared inbox using the HTTP tool catalog."""

from .base import Harness


class MCP(Harness):
    command = "mcp"
    name = "MCP через stdio для локального агента"

    def run(self, args):
        # Keep MCP SDK imports off the direct-reply and speech worker paths.
        from .mcp_tools import tools_for

        return tools_for(args.port).run(transport="stdio")
