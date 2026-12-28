"""Skills and memory work like Claude Code's: no folders in the user's folder.

Before, the app's skills and memory were mounted at /skills/ and /memory/
beside the user's files, so `ls /` on an empty folder listed two folders
the user never made. Now memory goes straight into the prompt, skills are
listed there by name and loaded with the `skill` tool, and the agent's
file tools only ever see the open folder.
"""

from __future__ import annotations

import os
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

from pos import agent, config, sandbox
from pos import skills as skills_mod


class Scripted(BaseChatModel):
    """Calls the given tool once, then answers "done"; keeps every prompt."""

    call: dict = {}
    seen: list = []

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "Scripted":
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        Scripted.seen.append(messages)
        if Scripted.call and not any(isinstance(m, ToolMessage) for m in messages):
            msg = AIMessage("", tool_calls=[{**Scripted.call, "id": "c1"}])
        else:
            msg = AIMessage("done")
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.fixture
def content(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """A skills dir with one skill (and its extra files) and a global memory."""
    skills_dir = tmp_path / "app-skills"
    pdf = skills_dir / "pdf"
    (pdf / "scripts").mkdir(parents=True)
    (pdf / "SKILL.md").write_text("---\nname: pdf\ndescription: Fill and read PDF forms.\n---\n# PDF\nRun scripts/fill.py.\n")
    (pdf / "scripts" / "fill.py").write_text("print('filled')\n")
    (pdf / "reference.md").write_text("Field names are case-sensitive.\n")
    (pdf / ".env").write_text("KEY=secret\n")
    memory_dir = tmp_path / "app-memory"
    memory_dir.mkdir()
    (memory_dir / "AGENTS.md").write_text("The user prefers short answers.\n")
    outside = tmp_path / "outside.txt"
    outside.write_text("not a skill file\n")
    monkeypatch.setattr(agent, "SKILLS_DIR", skills_dir)
    monkeypatch.setattr(agent, "MEMORY_DIR", memory_dir)
    monkeypatch.setattr(config, "build_model", lambda *a, **k: Scripted())
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "AGENTS.md").write_text("This project uses tabs.\n")
    (folder / "app.py").write_text("x = 1\n")
    return {"skills": skills_dir, "pdf": pdf, "folder": folder, "outside": outside}


def run(folder, call: dict | None = None, mode: str = "default") -> tuple[str, str]:
    """One turn; returns (system prompt, the tool's result or "")."""
    Scripted.call = call or {}
    Scripted.seen = []
    graph = agent.build_agent(InMemorySaver(), root_dir=str(folder), model_name="lmstudio:x", permission_mode=mode)
    out = graph.invoke({"messages": [{"role": "user", "content": "hi"}]}, {"configurable": {"thread_id": "t"}})
    system = Scripted.seen[0][0]
    results = [m for m in out["messages"] if isinstance(m, ToolMessage)]
    return str(system.content if not hasattr(system, "text") else system.text), (str(results[0].content) if results else "")


def test_ls_shows_only_the_users_files(content):
    _, listing = run(content["folder"], {"name": "ls", "args": {"path": "/"}})
    assert "app.py" in listing
    assert "/skills" not in listing and "/memory" not in listing


def test_both_memories_are_in_the_prompt_without_paths(content):
    system, _ = run(content["folder"])
    assert "The user prefers short answers." in system
    assert "This project uses tabs." in system
    assert "/memory/" not in system and "/skills/" not in system


def test_no_memory_block_without_an_agents_md(content, tmp_path, monkeypatch: pytest.MonkeyPatch):
    """No AGENTS.md anywhere: no empty "(No memory loaded)" block, which
    every new chat would pay for."""
    monkeypatch.setattr(agent, "MEMORY_DIR", tmp_path / "no-memory")
    bare = tmp_path / "bare"
    bare.mkdir()
    system, _ = run(bare)
    assert "agent_memory" not in system and "memory_guidelines" not in system
    # With one, it is there as before.
    system, _ = run(content["folder"])
    assert "<agent_memory>" in system and "This project uses tabs." in system


def test_skills_are_listed_by_name_and_loaded_with_the_tool(content):
    system, _ = run(content["folder"])
    assert "pdf" in system and "Fill and read PDF forms." in system
    assert 'skill("pdf")' in system or "skill(name" in system
    _, loaded = run(content["folder"], {"name": "skill", "args": {"name": "pdf"}})
    assert "Run scripts/fill.py." in loaded
    assert content["pdf"].resolve().as_posix() in loaded  # the real folder (forward slashes), for running its scripts
    assert "scripts/fill.py" in loaded and "reference.md" in loaded  # its extra files
    assert ".env" not in loaded


def test_a_skills_extra_file_can_be_read(content):
    tool = skills_mod.make_skill_tool(content["skills"])
    assert "case-sensitive" in tool.invoke({"name": "pdf", "file": "reference.md"})


@pytest.mark.parametrize("bad", ["../outside.txt", "../../outside.txt", "/etc/passwd", ".env", "scripts/../../outside.txt"])
def test_skill_files_stay_inside_the_skill(content, bad):
    tool = skills_mod.make_skill_tool(content["skills"])
    assert tool.invoke({"name": "pdf", "file": bad}).startswith("Refused")


def test_a_link_out_of_the_skill_is_refused(content):
    os.symlink(content["outside"], content["pdf"] / "sneaky.md")
    tool = skills_mod.make_skill_tool(content["skills"])
    assert tool.invoke({"name": "pdf", "file": "sneaky.md"}).startswith("Refused")


def test_unknown_skill_names_the_real_ones(content):
    tool = skills_mod.make_skill_tool(content["skills"])
    reply = tool.invoke({"name": "../pdf"})
    assert "Unknown skill" in reply and "pdf" in reply


def test_the_user_may_write_their_own_skills_folder(content):
    # Nothing is mounted there any more, so a project's own skills/ is just theirs.
    _, result = run(content["folder"], {"name": "write_file", "args": {"file_path": "/skills/notes.md", "content": "mine"}},
                    mode="acceptEdits")  # Manual asks before edits, as in Claude Code
    assert not result.startswith("Refused")
    assert (content["folder"] / "skills" / "notes.md").read_text() == "mine"


def test_shell_commands_can_read_the_skills_folder(tmp_path):
    skills_dir = tmp_path / "home" / "app" / "skills"
    skills_dir.mkdir(parents=True)
    args = sandbox.bwrap_args(str(tmp_path / "proj"), read_only=[str(skills_dir)])
    i = args.index(str(skills_dir.resolve()))
    assert args[i - 1] == "--ro-bind" and args[i + 1] == str(skills_dir.resolve())
    # After the home folder is hidden, or the hiding would cover it again.
    tmpfs_home = [j for j, a in enumerate(args) if a == "--tmpfs" and j + 1 < len(args) and args[j + 1] == str(os.path.expanduser("~"))]
    assert all(j < i for j in tmpfs_home)
