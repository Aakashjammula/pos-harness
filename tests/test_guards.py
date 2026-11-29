"""The agent's file tools can't reach secrets or rewrite skills and memory."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from langchain_core.messages import ToolMessage

from pos.guards import GuardMiddleware


def run(tool: str, args: dict, result: str = "fine") -> str:
    request = SimpleNamespace(tool_call={"name": tool, "args": args, "id": "c1"})
    called = {}

    def handler(req):
        called["yes"] = True
        return ToolMessage(content=result, tool_call_id="c1", name=tool)

    out = GuardMiddleware().wrap_tool_call(request, handler)
    return out.content if called.get("yes") or True else ""


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("read_file", {"file_path": "/.env"}),
        ("read_file", {"file_path": "/config/.env.local"}),
        ("read_file", {"file_path": "/home/me/.ssh/id_ed25519"}),
        ("read_file", {"file_path": "/certs/server.pem"}),
        ("edit_file", {"file_path": "/.env", "old_string": "a", "new_string": "b"}),
        ("write_file", {"file_path": "/.env", "content": "X=1"}),
    ],
)
def test_secret_files_are_refused(tool, args):
    assert "secret" in run(tool, args).lower()


def test_a_folder_named_skills_is_the_users_own():
    # Nothing is mounted at /skills/ or /memory/ any more (skills.py), so in
    # the open folder those are ordinary paths the user owns.
    assert run("write_file", {"file_path": "/skills/notes.md", "content": "mine"}) == "fine"
    assert run("edit_file", {"file_path": "/memory/AGENTS.md", "old_string": "a", "new_string": "b"}) == "fine"


@pytest.mark.parametrize("path", ["/", "", "."])
def test_deleting_the_whole_folder_is_refused(path):
    assert "whole folder" in run("delete", {"path": path}).lower()


def test_normal_files_pass_through():
    assert run("edit_file", {"file_path": "/src/app.py", "old_string": "a", "new_string": "b"}) == "fine"
    assert run("read_file", {"file_path": "/src/environment.py"}) == "fine"


def test_grep_drops_matches_inside_secret_files():
    raw = "/src/app.py:3: KEY = load()\n/.env:1: KEY=sk-123\n/a/.env.local:2: KEY=x"
    assert run("grep", {"pattern": "KEY"}, result=raw) == "/src/app.py:3: KEY = load()"


def test_grep_content_mode_drops_secret_files_lines():
    raw = "/.env:\n  1: API_KEY=sk-123\n/a.py:\n  2: x = 1\n/sub/.env.local:\n  3: T=t"
    assert run("grep", {"pattern": "."}, result=raw) == "/a.py:\n  2: x = 1"


def test_symlink_to_a_secret_is_refused(tmp_path):
    (tmp_path / ".env").write_text("API_KEY=sk-123\n")
    (tmp_path / "notes.txt").symlink_to(tmp_path / ".env")
    request = SimpleNamespace(tool_call={"name": "read_file", "args": {"file_path": "/notes.txt"}, "id": "c1"})
    out = GuardMiddleware(str(tmp_path)).wrap_tool_call(request, lambda r: ToolMessage("API_KEY=sk-123", tool_call_id="c1"))
    assert "secret" in out.content.lower()


def test_grep_through_a_symlink_to_a_secret_is_dropped(tmp_path):
    (tmp_path / ".env").write_text("API_KEY=sk-123\n")
    (tmp_path / "notes.txt").symlink_to(tmp_path / ".env")
    request = SimpleNamespace(tool_call={"name": "grep", "args": {"pattern": "KEY"}, "id": "c1"})
    raw = "/notes.txt:\n  1: API_KEY=sk-123\n/a.py:\n  2: KEY = 1"
    out = GuardMiddleware(str(tmp_path)).wrap_tool_call(request, lambda r: ToolMessage(raw, tool_call_id="c1"))
    assert "sk-123" not in out.content and "/a.py:" in out.content


@pytest.mark.parametrize("tool", ["write_file", "edit_file", "read_file", "delete"])
def test_pos_data_folder_is_off_limits(tool, tmp_path, monkeypatch):
    # With the open folder at home (the default root), pos's own data dir is
    # inside it: writing data/mcp.json there would add a connector that runs
    # unsandboxed on the next start, and checkpoint.db holds every chat.
    from pos import db

    data = tmp_path / "pos-harness" / "data"
    data.mkdir(parents=True)
    monkeypatch.setattr(db, "DB_DIR", data)
    guard = GuardMiddleware(str(tmp_path))
    request = SimpleNamespace(tool_call={"name": tool, "args": {"file_path": "/pos-harness/data/mcp.json"}, "id": "c1"})
    out = guard.wrap_tool_call(request, lambda r: "fine")
    assert isinstance(out, ToolMessage) and "Refused" in out.content


def test_sandbox_hides_pos_data_inside_the_folder(tmp_path, monkeypatch):
    # Read-only was not enough: `sqlite3 data/checkpoint.db` read the OAuth
    # tokens and mcp.json the connectors' API-key headers.
    from pos import db, sandbox

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(db, "DB_DIR", data)
    args = sandbox.bwrap_args(str(tmp_path), network=False)
    i = len(args) - 1 - args[::-1].index(str(data.resolve()))
    assert args[i - 1] == "--tmpfs" and args.index("--bind") < i
    assert str(data.resolve()) not in [args[j + 1] for j, a in enumerate(args) if a in ("--bind", "--ro-bind")]


def test_sandbox_hides_pos_data_outside_the_folder(tmp_path, monkeypatch):
    # In Docker pos's data is /data, outside both home and the open folder:
    # shell commands must not read the chats there.
    from pos import db, sandbox

    data = tmp_path / "data"
    data.mkdir()
    folder = tmp_path / "workspace"
    folder.mkdir()
    monkeypatch.setattr(db, "DB_DIR", data)
    args = sandbox.bwrap_args(str(folder), network=False)
    i = args.index(str(data.resolve()))
    assert args[i - 1] == "--tmpfs"
