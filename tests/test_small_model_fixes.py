"""Tests for small-model harness fixes (SparkACE vs pos forensic review)."""
from __future__ import annotations

from types import SimpleNamespace
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from pos import agent, local_reasoning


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
