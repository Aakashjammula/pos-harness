"""pos's Python connectors (pos/servers), without a network or a browser."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from pos.servers import web


def test_pages_become_readable_text():
    title, text = web.html_to_text(
        "<html><head><title>T</title><style>x{}</style></head><body><nav>menu</nav>"
        "<h2>Install</h2><p>Run <a href='/dl'>the installer</a>.</p><ul><li>one</li></ul>"
        "<script>evil()</script></body></html>",
        "https://example.com/docs/",
    )
    assert title == "T"
    assert "## Install" in text and "[the installer](https://example.com/dl)" in text and "- one" in text
    assert "evil" not in text and "menu" not in text


def test_pos_itself_and_non_web_urls_are_refused(monkeypatch):
    monkeypatch.setenv("POS_BLOCKED_ORIGINS", "http://localhost:8000;http://127.0.0.1:8000")
    for url in ("http://127.0.0.1:8000/tools", "http://localhost:8000/", "file:///etc/passwd"):
        assert asyncio.run(web.read_url(url)).startswith("Error:")
    assert web._blocked("http://127.0.0.1:9000/") is None


def test_a_page_read_is_capped_whatever_length_is_asked(monkeypatch):
    import httpx

    page = "<html><body><p>" + "word " * 10_000 + "</p></body></html>"

    class Client:
        def __init__(self, *a, **k): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return None
        async def get(self, url):
            return httpx.Response(200, text=page, headers={"content-type": "text/html"}, request=httpx.Request("GET", url))

    monkeypatch.setattr(web.httpx, "AsyncClient", Client)
    out = asyncio.run(web.read_url("https://example.com/", 0, 1_000_000))
    assert len(out) < web.MAX_CHARS + 200
    assert f"start_char={web.MAX_CHARS}" in out


def test_after_an_action_the_browser_sends_a_short_view():
    from pos.servers import browser

    text = "# Results\n" + "lorem ipsum " * 2000 + ' [e1 link "Next"]  [e2 textbox "Search" value="cats"] '

    class Page:
        url = "https://example.com/r"
        async def evaluate(self, js): return text
        async def title(self): return "Results"
        def is_closed(self): return False

    b = browser.Browser(False, set())
    b.page = Page()
    out = asyncio.run(b.brief())
    assert "Page URL: https://example.com/r" in out and "Page title: Results" in out
    assert '[e1 link "Next"]' in out and '[e2 textbox "Search" value="cats"]' in out
    assert "call browser_snapshot for the full page" in out
    assert len(out) < browser.BRIEF_TEXT_CHARS + 500
    assert len(asyncio.run(b.snapshot())) > browser.BRIEF_TEXT_CHARS * 2


def test_browser_type_picks_an_option_in_a_select():
    """8: fill() refuses a <select> ("Element is not an <input>"); pick by label, then value."""
    from pos.servers import browser

    class Select:
        options = {"Small": "sm", "Large": "lg"}
        picked = None
        async def evaluate(self, js): return "SELECT"
        async def fill(self, *a, **k): raise AssertionError("Element is not an <input>")
        async def select_option(self, label=None, value=None, timeout=None):
            hit = self.options.get(label) if label else (value if value in self.options.values() else None)
            if hit is None:
                raise TimeoutError("no option")
            self.picked = hit

    sel = Select()
    assert asyncio.run(browser.fill_or_select(sel, "Large")) and sel.picked == "lg"
    assert asyncio.run(browser.fill_or_select(sel, "sm")) and sel.picked == "sm"
    assert not asyncio.run(browser.fill_or_select(sel, "Huge"))
    assert "select" in browser._SNAPSHOT_JS and "SELECT: 'combobox'" not in browser._SNAPSHOT_JS


def test_tavily_extract_never_sends_local_addresses(monkeypatch):
    """19: http://127.0.0.1:8765/shop went to api.tavily.com."""
    from pos.servers import web

    sent: list = []

    class Client:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return None
        async def post(self, url, json=None):
            sent.append(json)
            return SimpleNamespace(status_code=200, json=lambda: {"results": [{"url": u, "raw_content": "ok"} for u in json["urls"]]})

    monkeypatch.setattr(web.httpx, "AsyncClient", Client)
    server = web.tavily_server()
    extract = server._tool_manager.get_tool("tavily_extract").fn
    local = ["http://127.0.0.1:8765/shop", "http://localhost:3000/", "http://192.168.1.5/", "http://[::1]/",
             "http://169.254.169.254/latest", "http://printer.local/", "http://intranet/"]
    out = asyncio.run(extract(local + ["https://example.com/"]))
    assert sent == [{"urls": ["https://example.com/"], "extract_depth": "basic"}]
    assert out.count("browser tool") == len(local)
    sent.clear()
    assert "browser tool" in asyncio.run(extract(["http://10.0.0.2/"])) and sent == []


def test_search_outputs_are_capped(monkeypatch):
    from pos.servers import browser, web

    assert browser.MAX_CHARS == 5_000
    assert web.SEARCH_MAX_CHARS == 6_000

    big_results = [{"title": f"T{i}", "url": f"https://example.com/{i}", "content": "x" * 2_000} for i in range(6)]

    class Client:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return None
        async def get(self, url, params=None):
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"results": big_results})
        async def post(self, url, json=None):
            return SimpleNamespace(status_code=200, json=lambda: {"results": big_results})

    monkeypatch.setattr(web.httpx, "AsyncClient", Client)
    sx = web.searxng_server()._tool_manager.get_tool("searxng_web_search").fn
    tv = web.tavily_server()._tool_manager.get_tool("tavily_search").fn
    out_sx = asyncio.run(sx("query"))
    out_tv = asyncio.run(tv("query"))
    for out in (out_sx, out_tv):
        assert len(out) < web.SEARCH_MAX_CHARS + 120
        assert "Truncated at 6,000" in out
