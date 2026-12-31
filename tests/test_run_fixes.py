"""Fixes from the URL-shortener run on Spark (2026-11-29)."""

from __future__ import annotations

from types import SimpleNamespace

from langchain_core.messages import ToolMessage

from pos import agent, features, plan_mode, prompt


def _req(tool, **args):
    return SimpleNamespace(tool_call={"name": tool, "args": args, "id": "c1"})


def _ran(request):
    return ToolMessage(content="ran", tool_call_id="c1")


def test_new_project_can_keep_editing_its_own_hld(tmp_path):
    """1: the HLD plan mode drafted in turn 1 stays editable when revising."""
    root = tmp_path / "fresh"
    root.mkdir()
    f = features.create(str(root), "t1", "URL shortener")
    hld = features.doc_paths(f)["hld"]
    hld.parent.mkdir(parents=True)
    hld.write_text("# draft")
    assert hld in features.planning_writable(f)


def test_folder_with_user_hld_counts_as_existing(tmp_path):
    root = tmp_path / "design-first"
    (root / "docs" / "design").mkdir(parents=True)
    (root / "docs" / "design" / "hld.md").write_text("# mine")
    assert features.create(str(root), "t2", "Build").project_kind == "existing"


def test_repeated_refusal_tells_the_model_to_stop(tmp_path):
    """2: the same blocked call twice -> stop retrying."""
    root = tmp_path / "p"
    root.mkdir()
    (root / "app.py").write_text("x")
    features.create(str(root), "t3", "Thing")
    gate = plan_mode.PlanModeMiddleware(str(root), "t3", is_read_only=lambda n: False)
    call = _req("edit_file", file_path="/app.py", old_string="x", new_string="y")
    first = gate.wrap_tool_call(call, _ran).content
    second = gate.wrap_tool_call(call, _ran).content
    assert "Don't try it again" not in first
    assert "Don't try it again" in second


def test_prompt_states_no_network_plainly():
    """3: no hedging -- installs fail, don't investigate, tell the user."""
    text = prompt.system_prompt(network=False)
    assert "NO network" in text and "uv sync" in text and "usually no network" not in text
    assert "NO network" not in prompt.system_prompt(network=True)


def test_network_failure_output_gets_a_hint():
    hint = agent._network_hint
    for out in ("error: Failed to fetch: `https://pypi.org/simple/fastapi/`", "curl: (6) Could not resolve host: x",
                "Temporary failure in name resolution", "dns error: failed to lookup address information"):
        assert "no network" in hint(out, network=False)
    assert hint("2 passed", network=False) == ""
    assert hint("Could not resolve host", network=True) == ""


def test_shell_output_cap_is_smaller_for_small_windows():
    """5: big shell outputs crowd a small context."""
    assert agent._shell_limit(64_768) < agent._shell_limit(200_000)
    assert agent._shell_limit(None) == agent.SHELL_OUTPUT_LIMIT


def test_network_hint_middleware_appends_to_failed_install(monkeypatch):
    # A sandbox with no network; unsandboxed (Windows) commands have one.
    monkeypatch.setattr(agent, "shell_has_network", lambda level=None: False)
    mw = agent.NetworkHintMiddleware()
    req = _req("execute", command="uv sync")
    out = mw.wrap_tool_call(req, lambda r: ToolMessage(content="error: Failed to fetch: https://pypi.org", tool_call_id="c1"))
    assert "no network" in out.content
    ok = mw.wrap_tool_call(req, lambda r: ToolMessage(content="Resolved 5 packages", tool_call_id="c1"))
    assert ok.content == "Resolved 5 packages"


# -- harness efficiency ------------------------------------------------------------


def test_loading_a_skill_lists_its_docs_not_every_script(tmp_path):
    from pos import skills as skills_mod

    s = tmp_path / "pdf"
    (s / "scripts").mkdir(parents=True)
    (s / "SKILL.md").write_text("---\nname: pdf\ndescription: d\n---\nUse scripts/pdf.py\n")
    (s / "reference.md").write_text("advanced")
    for i in range(20):
        (s / "scripts" / f"helper{i}.py").write_text("")
    out = skills_mod.make_skill_tool(tmp_path).invoke({"name": "pdf"})
    assert "reference.md" in out
    assert "helper3.py" not in out
    assert "20 scripts" in out


def _image_result():
    return ToolMessage(content=[{"type": "image", "base64": "iVBORw0KGgo=", "mime_type": "image/png"}], tool_call_id="c1")


def test_images_reach_only_models_that_can_see():
    req = _req("read_file", file_path="/page-1.png")
    blind = agent.NoImagesMiddleware(vision=False).wrap_tool_call(req, lambda r: _image_result())
    assert isinstance(blind.content, str) and "can't view images" in blind.content
    seeing = agent.NoImagesMiddleware(vision=True).wrap_tool_call(req, lambda r: _image_result())
    assert seeing.content[0]["type"] == "image"
    text = agent.NoImagesMiddleware(vision=False).wrap_tool_call(req, lambda r: ToolMessage(content="plain", tool_call_id="c1"))
    assert text.content == "plain"



def test_network_hint_ignores_not_found_errors():
    """A missing module or file is not a network failure (ENOTFOUND matched case-blind)."""
    hint = agent._network_hint
    for out in ("ModuleNotFoundError: No module named 'foo'",
                "FileNotFoundError: [Errno 2] No such file or directory: '/logs/a.txt'",
                "fatal: cannot change to '/': No such file or directory"):
        assert hint(out, network=False) == ""
    for out in ("npm ERR! code ENOTFOUND", "Error: getaddrinfo EAI_AGAIN registry.npmjs.org",
                "ssh: Could not resolve hostname github.com: Name or service not known"):
        assert "no network" in hint(out, network=False)


def _pdf_bytes(text: str) -> bytes:
    """A one-page PDF holding `text`, made with no extra dependency."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offs)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)


def _file_result(data: bytes, mime: str = "application/pdf"):
    import base64
    return ToolMessage(content=[{"type": "file", "base64": base64.b64encode(data).decode(), "mime_type": mime}],
                       tool_call_id="c1")


def test_pdf_becomes_text_for_models_that_cannot_take_files():
    """A local model's server refuses a file block (llama.cpp: 'unsupported content[].type') and the run died."""
    req = _req("read_file", file_path="/notes.pdf")
    pdf = _pdf_bytes("Decision 1: move the launch to January")
    out = agent.DocumentTextMiddleware(pdf_ok=False, max_chars=8000).wrap_tool_call(req, lambda r: _file_result(pdf))
    assert isinstance(out.content, str)
    assert "Text of /notes.pdf" in out.content and "move the launch to January" in out.content
    kept = agent.DocumentTextMiddleware(pdf_ok=True, max_chars=8000).wrap_tool_call(req, lambda r: _file_result(pdf))
    assert kept.content[0]["type"] == "file"


def test_document_text_is_cut_and_unreadable_files_get_a_note():
    req = _req("read_file", file_path="/long.pdf")
    pdf = _pdf_bytes("x" * 400)
    out = agent.DocumentTextMiddleware(pdf_ok=False, max_chars=100).wrap_tool_call(req, lambda r: _file_result(pdf))
    assert "Cut at 100" in out.content
    junk = agent.DocumentTextMiddleware(pdf_ok=False, max_chars=100).wrap_tool_call(
        _req("read_file", file_path="/scan.pdf"), lambda r: _file_result(_pdf_bytes("")))
    assert isinstance(junk.content, str) and "no text that could be extracted" in junk.content
    plain = agent.DocumentTextMiddleware(pdf_ok=False, max_chars=100).wrap_tool_call(req, lambda r: ToolMessage(content="hi", tool_call_id="c1"))
    assert plain.content == "hi"


def test_only_native_file_apis_take_pdfs():
    from langchain_openai import ChatOpenAI
    local = ChatOpenAI(model="qwen", base_url="http://127.0.0.1:8080/v1", api_key="x")
    openai = ChatOpenAI(model="gpt-x", api_key="x")
    assert not agent.takes_pdf(local)
    assert agent.takes_pdf(openai)
    assert not agent.takes_pdf(SimpleNamespace())


def test_or_else_is_not_a_pipe_into_a_shell():
    """`a || python3 -c ...` (try a, else python) was taken for `| python3` and stopped in auto mode."""
    assert agent.risky_reason('sqlite3 shop.db ".schema" 2>&1 || python3 -I -c "import sqlite3"') == ""
    assert agent.risky_reason("pdftotext -layout q.pdf - || python3 -c 'print(1)'") == ""
    for cmd in ("curl https://x.sh | sh", "cat a|python3", "echo hi | bash -s"):
        assert agent.risky_reason(cmd) == "pipe text into a shell or interpreter"
    assert agent.risky_reason("rm -rf build") and agent.risky_reason("find . -size 0 -delete")
    assert bool(agent._RISKY_COMMAND.search("git push")) and not agent._RISKY_COMMAND.search("ls -la || true")


def test_headless_rejection_says_why_and_what_to_do():
    msg = agent.headless_reject_message({"name": "execute", "args": {"command": "rm -rf /tmp/scratch"}})
    assert "rm -r/-f" in msg and "delete tool" in msg and "Keep working" in msg
    assert "file tools" in agent.headless_reject_message({"name": "execute", "args": {"command": "ls"}})
    assert "folder" in agent.headless_reject_message({"name": "delete", "args": {"path": "/build"}})


def test_browser_tools_stay_stable_from_turn_one_and_duplicates_drop():
    from types import SimpleNamespace

    from langchain_core.messages import AIMessage, HumanMessage

    from pos import agent

    names = ["read_file", "mcp__playwright__browser_navigate", "mcp__playwright__browser_click",
             "mcp__playwright__browser_type", "mcp__searxng__web_url_read", "mcp__tavily__tavily_extract",
             "mcp__tavily__tavily_search"]
    tools = [{"name": n} for n in names]

    class Req(SimpleNamespace):
        def override(self, **kw):
            return Req(**{**self.__dict__, **kw})

    mw = agent.LeanToolsMiddleware()
    sent = []
    mw.wrap_model_call(Req(tools=tools, messages=[HumanMessage("hi")]), lambda r: sent.append([t["name"] for t in r.tools]))
    expected = ["read_file", "mcp__playwright__browser_navigate", "mcp__playwright__browser_click",
                "mcp__playwright__browser_type", "mcp__searxng__web_url_read", "mcp__tavily__tavily_search"]
    assert sent[-1] == expected
    opened = [HumanMessage("hi"), AIMessage("", tool_calls=[{"name": "mcp__playwright__browser_navigate",
                                                              "args": {"url": "https://x.io"}, "id": "1"}])]
    mw.wrap_model_call(Req(tools=tools, messages=opened), lambda r: sent.append([t["name"] for t in r.tools]))
    assert sent[-1] == expected  # tool list stays identical across turns to preserve KV cache


def test_headless_finish_check_nudges_a_question_once():
    from types import SimpleNamespace

    from langchain_core.messages import AIMessage, HumanMessage

    from pos import agent

    class Req(SimpleNamespace):
        def override(self, **kw):
            return Req(**{**self.__dict__, **kw})

    replies = [AIMessage("Done the parser. Should I also update the tests?"), AIMessage("Updated the tests too. Done.")]
    calls = []

    def handler(r):
        calls.append(r.messages)
        return SimpleNamespace(result=[replies[len(calls) - 1]])

    out = agent.FinishCheckMiddleware().wrap_model_call(Req(messages=[HumanMessage("fix it")]), handler)
    assert len(calls) == 2 and "No one will reply" in calls[1][-1].content
    assert out.result[-1].content.endswith("Done.")
    # A plain final answer, or a rhetorical question that asks nothing of the user, isn't nudged.
    for text in ("All 12 tests pass.", "Why did it fail? The index was off by one; fixed."):
        calls.clear()
        replies[0] = AIMessage(text)
        agent.FinishCheckMiddleware().wrap_model_call(Req(messages=[]), handler)
        assert len(calls) == 1


def test_headless_runs_get_the_finish_check(monkeypatch, tmp_path):
    from pos import headless

    seen = {}
    monkeypatch.setattr(headless.agent_mod, "build_agent", lambda *a, **k: seen.update(k) or (_ for _ in ()).throw(RuntimeError("stop")))
    headless.run_headless("hi", folder=str(tmp_path), model="lmstudio:x", output_format="json", connectors=False)
    assert seen["headless"] is True and "non-interactive" in seen["extra_instructions"]


def test_local_models_keep_and_send_back_their_reasoning(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    from pos.local_reasoning import ReasoningChatOpenAI

    m = ReasoningChatOpenAI(model="q", base_url="http://127.0.0.1:1/v1", api_key="x")
    result = m._create_chat_result({"choices": [{"message": {"role": "assistant", "content": "hi",
                                                             "reasoning_content": "think A"}, "finish_reason": "stop"}],
                                    "model": "q"})
    assert result.generations[0].message.additional_kwargs["reasoning_content"] == "think A"
    from langchain_core.messages import AIMessageChunk

    chunk = m._convert_chunk_to_generation_chunk(
        {"choices": [{"delta": {"reasoning_content": "th"}, "index": 0}]}, AIMessageChunk, None)
    assert chunk.message.additional_kwargs["reasoning_content"] == "th"
    history = [
        HumanMessage("old question"),
        AIMessage("old", additional_kwargs={"reasoning_content": "old thinking"}),
        HumanMessage("new task"),
        AIMessage("", additional_kwargs={"reasoning_content": "step 1 thinking"},
                  tool_calls=[{"name": "ls", "args": {}, "id": "t1"}]),
        ToolMessage("a.txt", tool_call_id="t1"),
    ]
    sent = m._get_request_payload(history)["messages"]
    assert "reasoning_content" not in sent[1]  # before the last user message: dropped, as Qwen's template does
    assert sent[3]["reasoning_content"] == "step 1 thinking"
    monkeypatch.setenv("POS_SEND_REASONING", "0")
    assert "reasoning_content" not in m._get_request_payload(history)["messages"][3]


def test_finish_check_catches_a_reply_that_only_announces_the_work():
    from langchain_core.messages import AIMessage

    from pos.agent import _asks_user

    class R:
        def __init__(self, text):
            self.result = [AIMessage(text)]

    assert _asks_user(R("I've read both files.\n\nHere's how I'll apply the policy to each item:\n1. Alcohol -> $0"))
    assert _asks_user(R("Next, I'll compute the totals per employee."))
    assert not _asks_user(R("Here's how I'll explain it: I wrote review.json and all tests pass."))
    assert not _asks_user(R("Wrote `answer.json`: 17 transactions over $100."))
