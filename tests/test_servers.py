"""pos's Python connectors (pos/servers), without a network or a browser."""

from __future__ import annotations

import asyncio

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
