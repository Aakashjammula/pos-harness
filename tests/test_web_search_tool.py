"""The web search tool costs little prompt space: only what the model uses."""

from __future__ import annotations

import json

import pytest
from langchain_core.utils.function_calling import convert_to_openai_tool

from pos import agent


@pytest.fixture
def tool(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TAVILY_API_KEY", "test-key")
    return agent._web_search_tool()


def test_keeps_the_name_the_prompt_and_ui_use(tool):
    assert tool.name == "tavily_search"


def test_only_query_and_time_range(tool):
    params = convert_to_openai_tool(tool)["function"]["parameters"]
    assert set(params["properties"]) == {"query", "time_range"}
    assert params["required"] == ["query"]


def test_schema_is_small(tool):
    assert len(json.dumps(convert_to_openai_tool(tool))) < 900  # was ~6,500 chars


def test_passes_arguments_to_tavily(tool, monkeypatch: pytest.MonkeyPatch):
    from langchain_tavily import TavilySearch

    seen = {}
    monkeypatch.setattr(TavilySearch, "invoke", lambda self, args, *a, **k: seen.update(args) or {"results": []})
    tool.invoke({"query": "hyderabad weather", "time_range": "day"})
    assert seen == {"query": "hyderabad weather", "time_range": "day"}
