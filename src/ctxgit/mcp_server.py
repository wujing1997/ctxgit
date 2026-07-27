from __future__ import annotations

from typing import Any

from .index import ContextIndex, hits_as_dicts


def create_server() -> Any:
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise RuntimeError(
            'MCP support is not installed. Run: pip install "ctxgit[mcp]"'
        ) from exc

    server = FastMCP(
        "ctxgit-context",
        instructions=(
            "Read-only access to local Codex task history. Search first, inspect an "
            "outline, then read only the turns or tool outputs needed for the current task."
        ),
    )

    @server.tool()
    def search_threads(query: str, limit: int = 10, refresh: bool = True) -> list[dict[str, Any]]:
        """Search prior Codex task turns and return compact matching snippets."""
        index = ContextIndex()
        if refresh:
            index.refresh()
        return hits_as_dicts(index.search(query, limit=limit))

    @server.tool()
    def thread_outline(thread_id: str) -> dict[str, Any]:
        """Return task metadata and a short preview for every completed turn."""
        return ContextIndex().outline(thread_id)

    @server.tool()
    def read_turns(
        thread_id: str,
        start: int = 1,
        count: int = 5,
        include_tools: bool = False,
    ) -> dict[str, Any]:
        """Read a bounded range of completed turns from one prior task."""
        return ContextIndex().read_turns(
            thread_id, start=start, count=count, include_tools=include_tools
        )

    @server.tool()
    def read_tool_output(thread_id: str, call_id: str) -> dict[str, Any]:
        """Fetch a specific tool output by its call identifier."""
        return ContextIndex().read_tool_output(thread_id, call_id)

    return server


def run() -> None:
    create_server().run(transport="stdio")
