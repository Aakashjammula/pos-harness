"""Plan mode: read and ask only; the one thing it may write is its own docs."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from langchain_core.messages import ToolMessage

from pos import features, mcp, plan_mode


def _req(tool: str, **args):
    return SimpleNamespace(tool_call={"name": tool, "args": args, "id": "c1"})


def _ran(request):
    return ToolMessage(content="ran", tool_call_id="c1")


@pytest.fixture
def existing(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "app.py").write_text("print(1)")
    f = features.create(str(root), "t", "Add login")
    return root, f


def _gate(root, read_only=lambda name: False):
    return plan_mode.PlanModeMiddleware(str(root), "t", is_read_only=read_only)


def _result(mw, request):
    return mw.wrap_tool_call(request, _ran)


@pytest.mark.parametrize(
    "tool,args",
    [("read_file", {"file_path": "/app.py"}), ("grep", {"pattern": "x"}), ("ls", {"path": "/"}), ("explore_codebase", {"question": "where is login?"})],
)
def test_read_tools_run(existing, tool, args):
    root, _ = existing
    assert _result(_gate(root), _req(tool, **args)).content == "ran"


@pytest.mark.parametrize("tool,args", [("execute", {"command": "ls"}), ("delete", {"path": "/app.py"})])
def test_changing_tools_refused(existing, tool, args):
    root, _ = existing
    r = _result(_gate(root), _req(tool, **args))
    assert r.content.startswith(plan_mode.REFUSAL_PREFIX) and r.status == "error"


def test_write_to_feature_plan_allowed(existing):
    root, f = existing
    r = _result(_gate(root), _req("write_file", file_path=f"/docs/features/{f.slug}/plan.md", content="# Plan"))
    assert r.content == "ran"


def test_write_to_living_hld_refused_for_existing_project(existing):
    root, _ = existing
    r = _result(_gate(root), _req("write_file", file_path="/docs/design/hld.md", content="x"))
    assert r.content.startswith(plan_mode.REFUSAL_PREFIX)


@pytest.mark.parametrize("path", ["/docs/features/../../app.py", "/app.py", "/../outside.md"])
def test_write_escape_refused(existing, path):
    root, _ = existing
    assert _result(_gate(root), _req("write_file", file_path=path, content="x")).content.startswith(plan_mode.REFUSAL_PREFIX)


def test_symlinked_plan_dir_refused(existing, tmp_path):
    root, f = existing
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "docs" / "features").mkdir(parents=True)
    os.symlink(outside, root / "docs" / "features" / f.slug)
    r = _result(_gate(root), _req("write_file", file_path=f"/docs/features/{f.slug}/plan.md", content="x"))
    assert r.content.startswith(plan_mode.REFUSAL_PREFIX)


def test_mcp_tools_follow_pos_read_only_list(existing):
    root, _ = existing
    gate = _gate(root, read_only=lambda name: name == "mcp__tavily__tavily_search")
    assert _result(gate, _req("mcp__tavily__tavily_search", query="x")).content == "ran"
    assert _result(gate, _req("mcp__hisaab__create_entry", amount=1)).content.startswith(plan_mode.REFUSAL_PREFIX)


def test_private_docs_are_redirected_out_of_the_project(existing):
    root, f = existing
    mcp.save_settings({"private_design_folders": [str(root)]})
    docs = plan_mode.DesignDocsMiddleware(str(root), "t")
    path = f"/docs/features/{f.slug}/plan.md"
    w = docs.wrap_tool_call(_req("write_file", file_path=path, content="# Plan\nold"), _ran)
    assert w.content != "ran" and not (root / "docs").exists()
    assert features.doc_paths(f)["plan"].read_text() == "# Plan\nold"
    docs.wrap_tool_call(_req("edit_file", file_path=path, old_string="old", new_string="new"), _ran)
    assert "new" in docs.wrap_tool_call(_req("read_file", file_path=path), _ran).content
    assert docs.wrap_tool_call(_req("read_file", file_path="/app.py"), _ran).content == "ran"


def test_plan_mode_shows_no_approval_cards():
    """The gate refuses instead; a card for something that won't run would only confuse."""
    from pos import agent

    req = _req("execute", command="rm -rf /")
    assert agent._must_ask(req, set(), "plan", "/tmp") is False
    assert "plan" in agent.PERMISSION_MODES


def test_plan_middleware_only_in_plan_mode(tmp_path):
    from pos import agent

    names = lambda mode: [type(m).__name__ for m in agent._plan_middleware(mode, str(tmp_path), "t", {})]
    assert names("plan") == ["PlanModeMiddleware", "DesignDocsMiddleware"]
    assert names("manual") == ["DesignDocsMiddleware"]
    assert [type(m).__name__ for m in agent._plan_prompt_middleware("plan", str(tmp_path), "t")] == ["PlanPromptMiddleware"]
    assert agent._plan_prompt_middleware("manual", str(tmp_path), "t") == []


def test_plan_prompt_sits_just_before_the_folder_block(tmp_path, monkeypatch):
    """Its doc lines change between turns: only the folder block may follow it."""
    from langgraph.checkpoint.memory import InMemorySaver

    from pos import agent

    seen = {}
    real = agent.create_agent
    monkeypatch.setattr(agent, "create_agent", lambda *a, **k: seen.update(k) or real(*a, **k))
    agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:x", thread_id="t",
                      permission_mode="plan")
    kinds = [type(m).__name__ for m in seen["middleware"]]
    assert kinds[-2:] == ["PlanPromptMiddleware", "FolderMiddleware"]


# -- Task 3: the plan prompt, templates and submit_plan ---------------------------


def test_plan_prompt_lists_this_features_paths(existing):
    _, f = existing
    text = plan_mode.plan_prompt(f, first_turn=True)
    assert f"/docs/features/{f.slug}/plan.md" in text and f"/docs/features/{f.slug}/changes.md" in text
    assert "submit_plan" in text and "## plan.md" in text


def test_plan_prompt_new_project_has_no_changes_doc(tmp_path):
    root = tmp_path / "fresh"
    root.mkdir()
    f = features.create(str(root), "t9", "Start a todo app")
    text = plan_mode.plan_prompt(f, first_turn=True)
    assert "changes.md" not in text and "/docs/design/hld.md" in text


def test_plan_prompt_short_on_later_turns(existing):
    _, f = existing
    assert len(plan_mode.plan_prompt(f, first_turn=False)) < 600


def test_plan_prompt_under_budget(existing):
    _, f = existing
    assert len(plan_mode.plan_prompt(f, first_turn=True)) < 6000


def test_plan_prompt_has_the_templates():
    for heading in ("## plan.md", "## hld.md", "## lld.md", "```mermaid"):
        assert heading in plan_mode.TEMPLATES
    assert "## changes.md" in plan_mode.CHANGES_TEMPLATE


def _plan_run(folder, monkeypatch, calls, thread="tp", message="Add a login page"):
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langgraph.checkpoint.memory import InMemorySaver

    from pos import agent, config

    seen: list = []

    class Scripted(BaseChatModel):
        @property
        def _llm_type(self):
            return "scripted"

        def bind_tools(self, tools, **kw):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kw):
            seen.append(messages)
            done = sum(isinstance(m, ToolMessage) for m in messages)
            if done < len(calls):
                msg = AIMessage("", tool_calls=[{**calls[done], "id": f"c{done}"}])
            else:
                msg = AIMessage("ok")
            return ChatResult(generations=[ChatGeneration(message=msg)])

    monkeypatch.setattr(config, "build_model", lambda *a, **k: Scripted())
    graph = agent.build_agent(InMemorySaver(), root_dir=str(folder), model_name="lmstudio:x",
                              permission_mode="plan", cache_key=thread)
    out = graph.invoke({"messages": [{"role": "user", "content": message}]}, {"configurable": {"thread_id": thread}})
    return out, seen


def test_submit_plan_interrupts_with_feature_id(existing, monkeypatch):
    root, _ = existing
    out, seen = _plan_run(root, monkeypatch, [{"name": "submit_plan", "args": {}}])
    f = features.for_thread("tp")
    assert f is not None and f.title == "Add a login page"
    assert out["__interrupt__"][0].value == {"type": "plan", "feature_id": f.id}
    system = str(seen[0][0].content)
    assert "Plan mode" in system and f.slug in system


def test_mode_switch_back_reuses_feature(existing, monkeypatch):
    root, _ = existing
    _plan_run(root, monkeypatch, [], thread="tq")
    _plan_run(root, monkeypatch, [], thread="tq", message="also add logout")
    assert len([f for f in features.list_for(str(root)) if f.thread_id == "tq"]) == 1


def test_plan_mode_offers_only_read_only_connector_tools(monkeypatch, tmp_path):
    """Tools plan mode would refuse aren't offered: their descriptions cost context."""
    from langchain_core.tools import StructuredTool
    from langgraph.checkpoint.memory import InMemorySaver

    from pos import agent, config

    def tool(name):
        return StructuredTool.from_function(lambda: "x", name=name, description=f"{name} " * 50)

    read, write = tool("mcp__srv__search"), tool("mcp__srv__create")
    monkeypatch.setattr(agent.mcp.registry, "snapshot", lambda: ([read, write], {read.name: True, write.name: False}))
    seen = {}
    real = agent.create_agent

    def spy(*a, **k):
        seen["tools"] = [t.name for t in k.get("tools", [])]
        return real(*a, **k)

    monkeypatch.setattr(agent, "create_agent", spy)
    monkeypatch.setattr(config, "build_model", lambda *a, **k: __import__("test_skills_memory").Scripted())
    agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:x", permission_mode="plan", cache_key="tz")
    assert "mcp__srv__search" in seen["tools"] and "mcp__srv__create" not in seen["tools"]
    agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:x", permission_mode="manual", cache_key="tz2")
    assert "mcp__srv__create" in seen["tools"]


# -- token budget: small local models ------------------------------------------------


def _bound(monkeypatch, tmp_path, mode):
    """(system prompt, tool names, tool schemas json) one request would send."""
    import json

    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langchain_core.utils.function_calling import convert_to_openai_tool
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from pos import agent, config

    cap: dict = {}

    class Cap(BaseChatModel):
        @property
        def _llm_type(self):
            return "cap"

        def bind_tools(self, tools, **kw):
            cap["tools"] = [convert_to_openai_tool(t) for t in tools]
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kw):
            cap["system"] = str(messages[0].content)
            return ChatResult(generations=[ChatGeneration(message=AIMessage("ok"))])

    monkeypatch.setattr(config, "build_model", lambda *a, **k: Cap())
    (tmp_path / "app.py").write_text("x = 1\n")
    thread = f"budget-{mode}"
    g = agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:x", permission_mode=mode, cache_key=thread)
    g.invoke({"messages": [{"role": "user", "content": "Add a thing"}]}, {"configurable": {"thread_id": thread}})
    return cap["system"], [t["function"]["name"] for t in cap["tools"]], json.dumps(cap["tools"])


def test_plan_mode_offers_no_shell_or_delete(monkeypatch, tmp_path):
    _, names, _ = _bound(monkeypatch, tmp_path, "plan")
    assert "execute" not in names and "delete" not in names
    assert {"ls", "read_file", "write_file", "edit_file", "glob", "grep", "submit_plan"} <= set(names)


def test_plan_mode_embeds_templates_instead_of_skills(monkeypatch, tmp_path):
    system, names, _ = _bound(monkeypatch, tmp_path, "plan")
    assert "skill" not in names
    assert "pdf:" not in system and "test-driven-development:" not in system  # no skills list
    assert "## plan.md" in system and "```mermaid" in system  # templates inline


def test_plan_prompt_says_which_docs_exist(existing):
    root, f = existing
    hld = features.doc_paths(f)["hld"]
    hld.parent.mkdir(parents=True)
    hld.write_text("# HLD")
    text = plan_mode.plan_prompt(f, first_turn=True)
    assert "/docs/design/hld.md` (exists" in text
    assert "plan.md` (not written yet" in text


def test_plan_mode_request_fits_a_small_budget(monkeypatch, tmp_path):
    """System prompt + tool schemas of one plan-mode request (chars/3.6 ≈ tokens);
    pos's own cost, without whatever connectors are running."""
    from pos import agent

    monkeypatch.setattr(agent.mcp.registry, "snapshot", lambda: ([], {}))
    system, _, tools = _bound(monkeypatch, tmp_path, "plan")
    assert (len(system) + len(tools)) / 3.6 < 3300


def test_file_tool_descriptions_are_short_in_every_mode(monkeypatch, tmp_path):
    _, _, tools = _bound(monkeypatch, tmp_path, "manual")
    import json

    for t in json.loads(tools):
        if t["function"]["name"] in {"ls", "read_file", "write_file", "edit_file", "glob", "grep", "delete", "execute"}:
            assert len(t["function"]["description"]) < 700, t["function"]["name"]


def test_plan_mode_prompt_has_no_shell_or_skills_text(monkeypatch, tmp_path):
    plan, _, _ = _bound(monkeypatch, tmp_path, "plan")
    assert "`execute` runs shell commands" not in plan and "The shell does not share" not in plan
    assert "Skills are reference material" not in plan


def test_manual_mode_keeps_shell_text(monkeypatch, tmp_path):
    manual, _, _ = _bound(monkeypatch, tmp_path, "manual")
    assert "`execute` runs shell commands" in manual


# -- final review fixes -----------------------------------------------------------


def test_docs_only_folder_with_user_hld_is_existing_and_hld_untouched(tmp_path):
    """I3: a design-first folder's own HLD/LLD are never overwritten while planning."""
    root = tmp_path / "design-first"
    (root / "docs" / "design").mkdir(parents=True)
    (root / "docs" / "design" / "hld.md").write_text("# mine")
    f = features.create(str(root), "t-df", "Build it")
    assert features.doc_paths(f)["hld"] not in features.planning_writable(f)


def test_new_plan_in_a_chat_with_a_building_feature_starts_a_new_feature(existing, monkeypatch):
    """I4: picking Plan again after an approval plans something new."""
    root, _ = existing
    _plan_run(root, monkeypatch, [], thread="tb", message="First idea")
    first = features.for_thread("tb")
    features.update(first.id, status="building")
    _plan_run(root, monkeypatch, [], thread="tb", message="Second idea")
    now = features.for_thread("tb")
    assert now.id != first.id and now.title == "Second idea"
    assert features.get(first.id).status == "building"


def test_private_read_falls_back_to_the_projects_own_doc(existing):
    """I6: private mode still lets the model read the project's real HLD."""
    root, f = existing
    (root / "docs" / "design").mkdir(parents=True)
    (root / "docs" / "design" / "hld.md").write_text("# the team's HLD")
    mcp.save_settings({"private_design_folders": [str(root)]})
    docs = plan_mode.DesignDocsMiddleware(str(root), "t")
    assert docs.wrap_tool_call(_req("read_file", file_path="/docs/design/hld.md"), _ran).content == "ran"


def test_link_inside_the_project_cannot_redirect_a_doc_write(existing):
    """M2: a doc path that is a link to code is refused, even inside the folder."""
    root, f = existing
    plan_dir = root / "docs" / "features" / f.slug
    plan_dir.mkdir(parents=True)
    os.symlink(root / "app.py", plan_dir / "plan.md")
    r = _result(_gate(root), _req("edit_file", file_path=f"/docs/features/{f.slug}/plan.md", old_string="1", new_string="2"))
    assert r.content.startswith(plan_mode.REFUSAL_PREFIX)
