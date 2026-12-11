"""Fixes from the hard stress runs on small local models (2026-12-08/09)."""

from __future__ import annotations

import gzip
import sys
from types import SimpleNamespace

from langchain_core.messages import ToolMessage

from pos import agent, prompt


def _req(tool, **args):
    return SimpleNamespace(tool_call={"name": tool, "args": args, "id": "c1"})


def _out(text):
    return lambda request: ToolMessage(content=text, tool_call_id="c1")


FAILED = "[stderr] cd: /logs: No such file or directory\n\nExit code: 1"


# -- 9: the file tools' `/` used in the shell --------------------------------------


def test_failed_command_using_the_virtual_root_gets_the_real_path(tmp_path):
    (tmp_path / "logs").mkdir()
    mw = agent.PathHintMiddleware(str(tmp_path))
    for command in ("cd / && ls", "git -C / status", "cat /logs/app.log", "wc -l '/logs/a.txt'"):
        out = mw.wrap_tool_call(_req("execute", command=command), _out(FAILED)).content
        assert "[pos]" in out and tmp_path.as_posix() in out, command


def test_no_path_hint_on_success_or_real_paths(tmp_path):
    (tmp_path / "logs").mkdir()
    (tmp_path / "tmp").mkdir()
    mw = agent.PathHintMiddleware(str(tmp_path))
    ok = "fine\n[Command succeeded with exit code 0]"
    assert mw.wrap_tool_call(_req("execute", command="cat /logs/x"), _out(ok)).content == ok
    # /tmp and /usr exist on POSIX: a real path, not the folder's.
    commands = ["python3 -m pytest", "cd logs"]
    if sys.platform != "win32":
        commands.extend(["ls /tmp/x", "/usr/bin/false"])
    for command in commands:
        assert "[pos]" not in mw.wrap_tool_call(_req("execute", command=command), _out(FAILED)).content


def test_prompt_says_the_shell_has_no_virtual_root():
    text = prompt.system_prompt(network=False)
    assert "`cd /`" in text and "git -C /" in text


def test_read_file_truncation_suggests_a_path_the_shell_can_use(tmp_path):
    mw = agent.PathHintMiddleware(str(tmp_path))
    msg = ("[Output was truncated due to size limits. For example, if this is JSON, use "
           "execute(command='jq . /big_tasks.json') to pretty-print it with line breaks.]")
    out = mw.wrap_tool_call(_req("read_file", file_path="/big_tasks.json"), _out(msg)).content
    assert "jq . big_tasks.json" in out and "jq . /big" not in out
    scratch = msg.replace("/big_tasks.json", "/.pos/large_tool_results/x")
    out = mw.wrap_tool_call(_req("read_file", file_path="/.pos/large_tool_results/x"), _out(scratch)).content
    assert "jq" not in out and "offset and limit" in out


# -- 17: read_file on folders and binary files -------------------------------------


def test_read_file_on_a_folder_says_so(tmp_path):
    (tmp_path / "tests").mkdir()
    mw = agent.PathHintMiddleware(str(tmp_path))
    out = mw.wrap_tool_call(_req("read_file", file_path="/tests"), _out("Error: File '/tests' not found")).content
    assert "is a folder" in out and "ls" in out
    missing = "Error: File '/nope' not found"
    assert mw.wrap_tool_call(_req("read_file", file_path="/nope"), _out(missing)).content == missing


def test_read_file_on_binary_files_says_what_to_use(tmp_path):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "a.log.gz").write_bytes(gzip.compress(b"hello"))
    (tmp_path / "report.xlsx").write_bytes(b"PK\x03\x04rest")
    mw = agent.PathHintMiddleware(str(tmp_path))
    err = "Error: Error reading file '{}': 'utf-8' codec can't decode byte 0x8b in position 1: invalid start byte"
    out = mw.wrap_tool_call(_req("read_file", file_path="/logs/a.log.gz"), _out(err.format("/logs/a.log.gz"))).content
    assert "gzip" in out and "zcat logs/a.log.gz" in out
    out = mw.wrap_tool_call(_req("read_file", file_path="/report.xlsx"), _out(err.format("/report.xlsx"))).content
    assert "zip-based" in out and "skill" in out


# -- 18: the file tools can read a skill's folder, by the path the skill tool gives --


def test_file_tools_read_skill_folders_read_only(tmp_path, monkeypatch):
    from deepagents.backends import StateBackend

    skills = tmp_path / "skills"
    (skills / "xlsx" / "scripts").mkdir(parents=True)
    (skills / "xlsx" / "SKILL.md").write_text("---\nname: xlsx\n---\nUse scripts/make.py\n")
    (skills / "xlsx" / "scripts" / "make.py").write_text("print('hi')\n")
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(agent, "skill_dirs", lambda: [skills])
    backend = agent._FolderWithScratch(
        default=agent.FilesystemBackend(root_dir=project, virtual_mode=True),
        routes={**agent.skill_routes(), agent._SCRATCH: StateBackend()}, artifacts_root=agent._SCRATCH,
    )
    real = (skills / "xlsx" / "scripts" / "make.py").as_posix()
    read = backend.read(real)
    assert read.error is None and "print('hi')" in str(read.file_data)
    assert "make.py" in str(backend.ls((skills / "xlsx" / "scripts").as_posix()))
    assert "read-only" in (backend.write(f"{skills.as_posix()}/xlsx/new.py", "x").error or "")
    assert "read-only" in (backend.edit(real, "hi", "bye").error or "")
    assert (skills / "xlsx" / "scripts" / "make.py").read_text() == "print('hi')\n"
    # The open folder is unaffected.
    assert backend.write("/out.txt", "ok").error is None and (project / "out.txt").exists()


# -- 10: the file tools see the chat's shell /tmp ------------------------------------


def test_file_tools_tmp_is_the_shells_unless_the_folder_has_one(tmp_path, monkeypatch):
    from pos import sandbox

    monkeypatch.setattr(sandbox, "status", lambda: sandbox.SandboxStatus(True, ""))
    tmp = tmp_path / "chat-tmp"
    project = tmp_path / "project"
    project.mkdir()
    route = agent._tmp_route(str(project), tmp)["/tmp/"]
    (tmp / "pytest_out.txt").write_text("3 passed")
    assert "3 passed" in str(route.read("/pytest_out.txt").file_data)
    (project / "tmp").mkdir()
    assert agent._tmp_route(str(project), tmp) == {}
    monkeypatch.setattr(sandbox, "status", lambda: sandbox.SandboxStatus(False, "no bwrap"))
    (project / "tmp").rmdir()
    assert agent._tmp_route(str(project), tmp) == {}


# -- 12: every round's usage survives a summary mid-turn ------------------------------


def test_rounds_summarized_away_mid_turn_stay_in_the_trace():
    import threading

    from langchain_core.messages import AIMessage, HumanMessage

    from pos import app as app_mod

    def ai(i, calls=True):
        tool_calls = [{"name": "ls", "args": {}, "id": f"c{i}"}] if calls else []
        return AIMessage("", id=f"a{i}", tool_calls=tool_calls,
                         usage_metadata={"input_tokens": 100 * i, "output_tokens": 10, "total_tokens": 100 * i + 10})

    def tool(i):
        return ToolMessage(content="r", tool_call_id=f"c{i}")

    old = [HumanMessage("earlier", id="h0"), ai(0, calls=False)]
    states = [
        old + [HumanMessage("go", id="h1"), ai(1)],
        old + [HumanMessage("go", id="h1"), ai(1), tool(1), ai(2)],
        old + [HumanMessage("go", id="h1"), ai(1), tool(1), ai(2), tool(2)],
        # A summary replaced everything before round 3.
        [HumanMessage("summary", id="s"), ai(3), tool(3), ai(4, calls=False)],
    ]

    class Stream:
        def interleave(self, *names):
            return iter([("values", {"messages": s}) for s in states])

    out = {"text": "", "round": ""}
    list(app_mod._stream_turn(Stream(), threading.Event(), set(), out))
    final = states[-1]
    messages = app_mod._turn_messages(out["produced"], [m for m in final if m.id not in {"h0", "a0"}], old)
    rounds = agent_trace_rounds(messages)
    assert [r["input_tokens"] for r in rounds] == [100, 200, 300, 400]


def agent_trace_rounds(messages):
    from pos import trace

    return trace.build_trace(messages, reasoning_effort="", model_spec="lmstudio:x")["usage"]["rounds"]


# -- 11: a tool call with invalid JSON is asked for again, once -----------------------


def test_invalid_tool_call_json_is_retried_once():
    from langchain_core.messages import AIMessage, HumanMessage

    mw = agent.ToolJsonRetryMiddleware()
    calls = []

    class Request:
        def __init__(self, messages):
            self.messages = messages

        def override(self, messages):
            return Request(messages)

    def flaky(request):
        calls.append(request.messages)
        if len(calls) == 1:
            raise RuntimeError("Unterminated string in JSON at position 2090 (line 1 column 2091)")
        return SimpleNamespace(result=[AIMessage("ok")])

    out = mw.wrap_model_call(Request([HumanMessage("write it")]), flaky)
    assert out.result[0].text == "ok" and len(calls) == 2
    assert "not valid JSON" in calls[1][-1].content

    # Only once: a second failure is the turn's error, explained.
    def broken(request):
        raise RuntimeError("Unterminated string in JSON at position 10")

    import pytest

    from pos import errors

    with pytest.raises(RuntimeError) as e:
        mw.wrap_model_call(Request([]), broken)
    assert "valid JSON" in errors.explain(e.value, "lmstudio:x")
    # Other errors pass straight through.
    with pytest.raises(ValueError):
        mw.wrap_model_call(Request([]), lambda r: (_ for _ in ()).throw(ValueError("context size has been exceeded")))


def test_unparsable_tool_calls_are_retried():
    from langchain_core.messages import AIMessage

    mw = agent.ToolJsonRetryMiddleware()
    bad = AIMessage("", invalid_tool_calls=[{"name": "write_file", "args": '{"content": "abc', "id": "x",
                                             "error": "bad json", "type": "invalid_tool_call"}])
    replies = iter([SimpleNamespace(result=[bad]), SimpleNamespace(result=[AIMessage("fixed")])])

    class Request:
        messages: list = []

        def override(self, messages):
            return self

    assert mw.wrap_model_call(Request(), lambda r: next(replies)).result[0].text == "fixed"


def test_prompt_says_tmp_is_kept_only_when_sandboxed():
    assert "kept between commands" in prompt.system_prompt(network=False)
    unsandboxed = prompt.system_prompt(network=True, sandboxed=False)
    assert "kept between commands" not in unsandboxed and "There is no `/mnt`, `/tmp`" in unsandboxed
