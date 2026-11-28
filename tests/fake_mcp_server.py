"""A tiny stdio MCP server for tests: one read-only tool, one writing tool,
and a counter that proves the session stays open between calls.

`--sleep N` waits N seconds before answering anything (a hanging server)."""

import sys
import time

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

if "--sleep" in sys.argv:
    time.sleep(float(sys.argv[sys.argv.index("--sleep") + 1]))

server = FastMCP("fake")
_count = 0


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def echo(text: str) -> str:
    """Repeats the text."""
    return f"echo:{text}"


@server.tool(annotations=ToolAnnotations(readOnlyHint=False))
def write_note(text: str) -> str:
    """Pretends to save a note."""
    return f"saved:{text}"


@server.tool()
def no_hint() -> str:
    """Has no annotations at all."""
    return "ok"


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def counter() -> int:
    """Returns 1, then 2, ... (state lives in the one session)."""
    global _count
    _count += 1
    return _count


if __name__ == "__main__":
    server.run("stdio")
