"""A tiny stdio MCP server for tests: one read-only tool, one writing tool,
and a counter that proves the session stays open between calls.

`--sleep N` waits N seconds before answering anything (a hanging server)."""

import asyncio
import os
import sys
import time

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

if "--sleep" in sys.argv:
    time.sleep(float(sys.argv[sys.argv.index("--sleep") + 1]))

if "--fail-first" in sys.argv:
    # Exits on the first start only, like a helper container not ready yet.
    flag = sys.argv[sys.argv.index("--fail-first") + 1]
    if not os.path.exists(flag):
        open(flag, "w").close()
        sys.exit(1)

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


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def slow(seconds: float) -> str:
    """Sleeps, then answers."""
    await asyncio.sleep(seconds)
    return "late"


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def die() -> str:
    """Kills the server process mid-call."""
    os._exit(1)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def getenv(name: str) -> str:
    """Returns an environment variable of the server process ('' if unset)."""
    return os.environ.get(name, "")


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def boom() -> str:
    """Always fails (an isError result)."""
    raise ValueError("kaboom")


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def pid() -> int:
    """This server's process id."""
    return os.getpid()


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def cwd() -> str:
    """The directory this server runs in."""
    return os.getcwd()


if __name__ == "__main__":
    server.run("stdio")
