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
    monkeypatch.setattr(agent, "shell_has_network", lambda: False)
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
