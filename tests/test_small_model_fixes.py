"""Tests for small-model harness fixes (SparkACE vs pos forensic review)."""
from __future__ import annotations

import base64
from pathlib import Path
from types import SimpleNamespace
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGenerationChunk

from pos import agent, cmd_checks, local_reasoning


def test_real_path_accepts_relative_and_strips_partial_workspace_tail(tmp_path):
    work = tmp_path / "code_perf" / "work"
    work.mkdir(parents=True)
    (work / "pairs.py").write_text("x = 1\n")

    mw = agent.RealPathMiddleware(str(work))
    assert mw._fix("pairs.py") == "/pairs.py"
    assert mw._fix("./pairs.py") == "/pairs.py"
    assert mw._fix(".") == "/"
    assert mw._fix("/code_perf/work/pairs.py") == "/pairs.py"
    assert mw._fix("/work/pairs.py") == "/pairs.py"
    assert mw._fix("/code/work/duration.py") == "/duration.py"
    # Existing real subdir inside workspace is never stripped
    (work / "src").mkdir()
    assert mw._fix("/src/app.py") == "/src/app.py"


def test_clamp_grep_truncates_minified_xml_line():
    huge = "word/styles.xml:1:" + ("<w:style/>" * 8000)
    msg = ToolMessage(content=huge, tool_call_id="c1")
    out = agent._clamp_grep(msg, max_chars=2000)
    assert isinstance(out.content, str)
    assert len(out.content) < 500
    assert "[line truncated]" in out.content


def test_local_reasoning_keeps_latest_step_only(monkeypatch):
    monkeypatch.delenv("POS_SEND_REASONING", raising=False)
    llm = local_reasoning.ReasoningChatOpenAI(model="spark-x2.6-4b", base_url="http://127.0.0.1:8080/v1", api_key="x")
    msgs = [
        HumanMessage("do task"),
        AIMessage("step 1", additional_kwargs={"reasoning_content": "old thought"}),
        ToolMessage("ok", tool_call_id="1"),
        AIMessage("step 2", additional_kwargs={"reasoning_content": "latest thought"}),
        ToolMessage("ok2", tool_call_id="2"),
    ]
    payload = llm._get_request_payload(msgs)
    sent = payload["messages"]
    assert "reasoning_content" not in sent[1]
    assert sent[3]["reasoning_content"] == "latest thought"


def test_finish_check_nudges_when_requested_file_missing(tmp_path):
    (tmp_path / "duplicates.txt").write_text("a\nb\n")
    req = SimpleNamespace(messages=[HumanMessage("Find duplicates and write them to dupes.txt.")])
    resp = SimpleNamespace(result=[AIMessage("Done. dupes.txt contains the duplicate paths.")])
    note = agent._missing_deliverables(req, resp, str(tmp_path))
    assert note is not None
    assert "dupes.txt" in note
    assert "duplicates.txt" in note

    # Once the requested file exists, no nudge is emitted.
    (tmp_path / "dupes.txt").write_text("a\nb\n")
    assert agent._missing_deliverables(req, resp, str(tmp_path)) is None


def test_local_classifier_disables_thinking(monkeypatch, tmp_path):
    captured = {}

    def fake_build(spec, **kwargs):
        captured["spec"] = spec
        captured["kwargs"] = kwargs
        return SimpleNamespace(spec=spec, kwargs=kwargs)

    monkeypatch.setattr(agent.config, "build_model", fake_build)
    main_model = SimpleNamespace(kind="main")
    clf = agent._classifier_model("llamacpp:spark-x2.6-4b", main_model, "auto", str(tmp_path))
    assert clf is not main_model
    assert captured["spec"] == "llamacpp:spark-x2.6-4b"
    assert captured["kwargs"]["max_tokens"] == 128
    assert captured["kwargs"]["reasoning_effort"] == "none"
    assert captured["kwargs"]["extra_body"]["chat_template_kwargs"]["enable_thinking"] is False


# --- Fix 1: Image magic-byte validation --------------------------------------

def test_image_magic_bytes_validation_allows_valid_formats_for_vision():
    valid_samples = [
        ("a.jpg", "image/jpeg", b"\xff\xd8\xff\xe0rest"),
        ("b.png", "image/png", b"\x89PNG\r\n\x1a\nrest"),
        ("c.gif", "image/gif", b"GIF89arest"),
        ("d.gif", "image/gif", b"GIF87arest"),
        ("e.webp", "image/webp", b"RIFF1234WEBPrest"),
    ]
    mw = agent.NoImagesMiddleware(vision=True)
    for fname, mime, payload in valid_samples:
        req = SimpleNamespace(tool_call={"name": "read_file", "args": {"file_path": f"/{fname}"}})
        msg = ToolMessage(
            content=[{"type": "image", "base64": base64.b64encode(payload).decode(), "mime_type": mime}],
            tool_call_id="c1",
        )
        out = mw._strip(req, msg)
        assert out is msg


def test_image_magic_bytes_replaces_invalid_payload_even_with_vision():
    mw = agent.NoImagesMiddleware(vision=True)
    req = SimpleNamespace(tool_call={"name": "read_file", "args": {"file_path": "/photo.jpg"}})

    # Plain ASCII text masquerading as a .jpg (the shell_dupes crash case)
    msg = ToolMessage(
        content=[{"type": "image", "base64": base64.b64encode(b"AAA").decode(), "mime_type": "image/jpeg"}],
        tool_call_id="c1",
    )
    out = mw._strip(req, msg)
    assert isinstance(out.content, list) and len(out.content) == 1
    assert out.content[0]["type"] == "text"
    assert "not a valid image" in out.content[0]["text"]
    assert "AAA" in out.content[0]["text"]

    # Long printable payload preview is capped at 200 chars
    long_text = ("X" * 350).encode()
    msg_long = ToolMessage(
        content=[{"type": "image", "base64": base64.b64encode(long_text).decode(), "mime_type": "image/jpeg"}],
        tool_call_id="c2",
    )
    out_long = mw._strip(req, msg_long)
    assert "X" * 200 in out_long.content[0]["text"]
    assert "X" * 201 not in out_long.content[0]["text"]

    # Non-UTF8 binary garbage does not crash and emits no garbled preview
    msg_bin = ToolMessage(
        content=[{"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(b"\x00\xfe\xff\x01").decode()}}],
        tool_call_id="c3",
    )
    out_bin = mw._strip(req, msg_bin)
    assert out_bin.content[0]["type"] == "text"
    assert "not a valid image" in out_bin.content[0]["text"]
    assert "Preview:" not in out_bin.content[0]["text"]


# --- Fix 2: reads_secret --exclude + headless_reject_message reason ----------

def test_reads_secret_ignores_exclude_flags_but_catches_real_reads(tmp_path):
    assert not cmd_checks.reads_secret("tar -czf backup.tar.gz --exclude=.env .", [tmp_path])
    assert not cmd_checks.reads_secret("tar -czf backup.tar.gz --exclude '.env' .", [tmp_path])
    assert not cmd_checks.reads_secret("tar -czf backup.tar.gz --exclude '*.env' --exclude-dir=.git .", [tmp_path])
    assert not cmd_checks.reads_secret("rg --ignore=.env --ignore-glob='*.env' foo .", [tmp_path])
    assert not cmd_checks.reads_secret("rsync -a --exclude .env src/ dst/", [tmp_path])

    # Actual reads/copies/archives of .env are still flagged
    assert cmd_checks.reads_secret("cat .env", [tmp_path])
    assert cmd_checks.reads_secret("tar -czf backup.tar.gz .env", [tmp_path])
    assert cmd_checks.reads_secret("tar -czf backup.tar.gz --exclude=*.log .env", [tmp_path])
    assert cmd_checks.reads_secret("cp .env /tmp/leak", [tmp_path])
    # --exclude-from reads the file itself, so it must still be flagged
    assert cmd_checks.reads_secret("tar -czf backup.tar.gz --exclude-from=.env .", [tmp_path])


def test_headless_reject_message_includes_permission_reason():
    msg = agent.headless_reject_message(
        {"name": "execute", "args": {"command": "cat .env"}},
        reason="it reads a file that holds secrets",
    )
    assert "it reads a file that holds secrets" in msg
    assert "Adjust the command" in msg


# --- Fix 3: skills/docx/SKILL.md in-place edit guidance ----------------------

def test_docx_skill_distinguishes_in_place_edits_from_redlines():
    skill_md = Path(__file__).resolve().parent.parent / "skills" / "docx" / "SKILL.md"
    text = skill_md.read_text(encoding="utf-8")
    assert "redline.py" in text
    assert "python-docx" in text


# --- Fix 4: Local-only thinking budget cap & tail repetition guard -----------

def test_detect_tail_repetition_budget_and_loop():
    normal = "Step 1: read file.\nStep 2: parse rows.\nStep 3: write output.\n"
    assert not local_reasoning.detect_tail_repetition(normal)

    # Exceeding 16,000 chars triggers budget cap
    oversized = "a" * 100 + "".join(f" step-{i} " for i in range(2500))
    assert len(oversized) > local_reasoning.REASONING_BUDGET_CHARS
    assert local_reasoning.detect_tail_repetition(oversized)
    assert len(local_reasoning.truncate_runaway_reasoning(oversized)) <= local_reasoning.REASONING_BUDGET_CHARS

    # Contiguous tail loop: >= 400 chars span, >= 8 repeats
    unit = "Wait, let me double-check the column sum formula again.\n"  # 56 chars * 8 = 448 chars >= 400
    looped = "Initial analysis complete.\n" + (unit * 9)
    assert local_reasoning.detect_tail_repetition(looped)
    cleaned = local_reasoning.truncate_runaway_reasoning(looped)
    assert cleaned == "Initial analysis complete."


def test_reasoning_chat_openai_stream_stops_early_on_runaway(monkeypatch):
    llm = local_reasoning.ReasoningChatOpenAI(model="spark-x2.6-4b", base_url="http://127.0.0.1:8080/v1", api_key="x")
    unit = "Re-checking the same hypothesis over and over again!!\n"  # 54 chars
    emitted = 0

    def fake_parent_stream(self, *args, **kwargs):
        nonlocal emitted
        for i in range(100):
            emitted += 1
            msg = AIMessageChunk(content="", additional_kwargs={local_reasoning.FIELD: unit})
            yield ChatGenerationChunk(message=msg)

    monkeypatch.setattr(local_reasoning.ChatOpenAI, "_stream", fake_parent_stream)
    chunks = list(llm._stream([HumanMessage("solve")]))
    assert emitted < 30  # stopped well before all 100 chunks
    assert chunks[-1].message.additional_kwargs.get(local_reasoning.TRUNCATED_FLAG) is True


def test_local_reasoning_guard_middleware_nudges_once_without_thinking():
    class Req(SimpleNamespace):
        def override(self, **kw):
            return Req(**{**self.__dict__, **kw})

    mw = agent.LocalReasoningGuardMiddleware()
    unit = "Wait, let me re-verify that same constraint one more time.\n"
    runaway_ai = AIMessage(
        content="",
        additional_kwargs={
            local_reasoning.FIELD: "Plan: edit app.py.\n" + (unit * 10),
            local_reasoning.TRUNCATED_FLAG: True,
        },
    )
    final_ai = AIMessage(content="Done editing app.py.")

    calls = []

    def handler(req):
        calls.append(req)
        if len(calls) == 1:
            return SimpleNamespace(result=[runaway_ai])
        return SimpleNamespace(result=[final_ai])

    out = mw.wrap_model_call(Req(messages=[HumanMessage("fix bug")], model_settings={}), handler)
    assert out.result[-1].content == "Done editing app.py."
    assert len(calls) == 2
    second_req = calls[1]
    assert second_req.model_settings["reasoning_effort"] == "none"
    assert second_req.model_settings["extra_body"]["chat_template_kwargs"]["enable_thinking"] is False
    assert second_req.messages[-1].content == local_reasoning.STOP_THINKING_NUDGE
    # Looped tail was truncated cleanly before passing reasoning context
    assert second_req.messages[-2].content == "Plan: edit app.py."


# --- Fix 5: RepeatErrorMiddleware --------------------------------------------

def test_repeat_error_middleware_triggers_and_resets():
    mw = agent.RepeatErrorMiddleware()
    req_exec = SimpleNamespace(tool_call={"name": "execute", "args": {"command": "pytest"}})

    def run(req, content, status="success"):
        msg = ToolMessage(content=content, tool_call_id="t1", status=status)
        return mw.wrap_tool_call(req, lambda _r: msg)

    # Identical error 3 times triggers on the 3rd
    r1 = run(req_exec, "SyntaxError: bad\nExit code: 1")
    r2 = run(req_exec, "SyntaxError: bad\nExit code: 1")
    r3 = run(req_exec, "SyntaxError: bad\nExit code: 1")
    assert agent._REPEAT_ERROR_NOTE not in r1.content
    assert agent._REPEAT_ERROR_NOTE not in r2.content
    assert agent._REPEAT_ERROR_NOTE in r3.content

    # Successful execute resets counters
    ok = run(req_exec, "All tests passed\nExit code: 0")
    assert agent._REPEAT_ERROR_NOTE not in ok.content

    # 6 consecutive distinct execute failures trigger on the 6th
    for i in range(1, 6):
        ri = run(req_exec, f"Error #{i}\nExit code: 1")
        assert agent._REPEAT_ERROR_NOTE not in ri.content
    r6 = run(req_exec, "Error #6\nExit code: 1")
    assert agent._REPEAT_ERROR_NOTE in r6.content
