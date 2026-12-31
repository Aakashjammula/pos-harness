"""Web search and page reading: the SearXNG and Tavily connectors.

    python -m pos.servers.web searxng   # needs SEARXNG_URL
    python -m pos.servers.web tavily    # needs TAVILY_API_KEY

Tool names and arguments match the npm servers they replace
(mcp-searxng, tavily-mcp), so old chats and the approval rules still fit.
"""

from __future__ import annotations

import ipaddress
import os
import re
import sys
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from mcp.server.fastmcp import FastMCP

TIMEOUT = 20.0
# Characters of a page per call (about 2,000 tokens): a small local model's
# whole window may be 32K. Longer pages are read on with startChar.
MAX_CHARS = 8_000
SEARCH_MAX_CHARS = 6_000
_UA = "Mozilla/5.0 (compatible; pos-harness)"


def _cap_search_output(text: str, limit: int = SEARCH_MAX_CHARS) -> str:
    """Caps formatted search results so verbose snippets don't bloat context."""
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + f"\n\n[Truncated at {limit:,} of {len(text):,} characters.]"


# -- reading a page ---------------------------------------------------------------

_SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "head", "nav", "footer", "form"}
_BLOCK = {"p", "div", "section", "article", "main", "header", "li", "tr", "br", "table", "ul", "ol",
          "pre", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "dd", "dt", "figure"}


class _Text(HTMLParser):
    """HTML to readable text: headings as `#`, links as [text](url), lists as `-`."""

    def __init__(self, base: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base = base
        self.out: list[str] = []
        self.skip = 0
        self.pre = 0
        self.href: str | None = None
        self.link_text: list[str] = []
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self._in_title = True
        if tag in _SKIP:
            self.skip += 1
            return
        if self.skip:
            return
        if tag in _BLOCK:
            self.out.append("\n")
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.out.append("#" * int(tag[1]) + " ")
        elif tag == "li":
            self.out.append("- ")
        elif tag == "pre":
            self.pre += 1
            self.out.append("```\n")
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            if href and not href.startswith(("#", "javascript:")):
                self.href = urljoin(self.base, href)
                self.link_text = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag == "a" and self.href is not None:
            text = " ".join("".join(self.link_text).split())
            self.out.append(f"[{text}]({self.href})" if text else "")
            self.href = None
        elif tag == "pre":
            self.pre = max(0, self.pre - 1)
            self.out.append("\n```")
        if tag in _BLOCK:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        if self.skip:
            return
        if self.href is not None:
            self.link_text.append(data)
        elif self.pre:
            self.out.append(data)
        else:
            self.out.append(re.sub(r"\s+", " ", data))

    def text(self) -> str:
        joined = "".join(self.out)
        lines = [line.strip() if not line.startswith("```") else line for line in joined.split("\n")]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def html_to_text(html: str, base: str = "") -> tuple[str, str]:
    """(title, text) of an HTML page."""
    parser = _Text(base)
    parser.feed(html)
    parser.close()
    return " ".join(parser.title.split()), parser.text()


def _is_local_host(host: str) -> bool:
    """Whether `host` names this machine (localhost, ::1, 0.0.0.0, 127.0.0.0/8)."""
    h = host.strip().strip("[]").rstrip(".").lower()
    if not h:
        return False
    if h == "localhost" or h.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_unspecified


def _blocked(url: str) -> str | None:
    """Why `url` may not be read, or None. pos itself is never fetched: a
    page could otherwise have the agent call pos's own API."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return "only http and https URLs can be read"
    host = (parts.hostname or "").strip("[]").rstrip(".").lower()
    port = parts.port or (443 if parts.scheme == "https" else 80)
    for origin in filter(None, os.environ.get("POS_BLOCKED_ORIGINS", "").split(";")):
        o = urlsplit(origin)
        o_host = (o.hostname or "").strip("[]").rstrip(".").lower()
        o_port = o.port or (443 if o.scheme == "https" else 80)
        if port == o_port and (host == o_host or (_is_local_host(o_host) and _is_local_host(host))):
            return "pos's own address can't be read"
    return None


def _private(url: str) -> bool:
    """Whether `url` names this machine or the local network: loopback,
    private and link-local addresses, `localhost`, `.local`/`.internal`
    names and single-label intranet hosts. Such a URL means nothing to a
    remote service, and sending it there would leak it."""
    host = (urlsplit(url).hostname or "").strip("[]").rstrip(".").lower()
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." not in host or host.endswith((".localhost", ".local", ".internal", ".lan", ".home.arpa"))
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified


_MAX_REDIRECTS = 10


async def read_url(url: str, start_char: int = 0, max_length: int = MAX_CHARS) -> str:
    """A page's text, or a one-line error."""
    # The model may ask for more, but gets no more than MAX_CHARS per call.
    max_length = max(1, min(max_length, MAX_CHARS))
    if why := _blocked(url):
        return f"Error: {why}."
    current = url
    origin_private = _private(url)
    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=TIMEOUT, headers={"User-Agent": _UA}) as c:
            for _ in range(_MAX_REDIRECTS + 1):
                r = await c.get(current)
                if r.status_code in (301, 302, 303, 307, 308) and (loc := r.headers.get("location")):
                    next_url = urljoin(current, loc)
                    if why := _blocked(next_url):
                        return f"Error: redirect blocked ({why})."
                    if not origin_private and _private(next_url):
                        return "Error: redirect to a private or local address is not allowed."
                    current = next_url
                    continue
                break
            else:
                return f"Error: too many redirects fetching {url}."
    except httpx.HTTPError as e:
        return f"Error: could not fetch {url}: {e}"
    if r.status_code >= 400:
        return f"Error: {url} returned HTTP {r.status_code}."
    kind = r.headers.get("content-type", "")
    if "html" in kind or r.text.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
        title, text = html_to_text(r.text, str(r.url))
        text = f"# {title}\n\n{text}" if title else text
    elif kind.startswith(("text/", "application/json", "application/xml")):
        text = r.text
    else:
        return f"Error: {url} is {kind or 'binary'}, not a page."
    piece = text[start_char:start_char + max_length]
    if start_char + max_length < len(text):
        piece += f"\n\n[Truncated: {len(text)} characters in all; read on with start_char={start_char + max_length}.]"
    return piece or "(empty page)"


# -- SearXNG ----------------------------------------------------------------------


def searxng_server() -> FastMCP:
    server = FastMCP("searxng")
    base = os.environ.get("SEARXNG_URL", "").rstrip("/")

    @server.tool()
    async def searxng_web_search(query: str, pageno: int = 1, time_range: str = "", language: str = "all",
                           safesearch: int = 0) -> str:
        """Search the web. time_range: "", day, month or year."""
        params: dict[str, Any] = {"q": query, "format": "json", "pageno": pageno, "language": language,
                                  "safesearch": safesearch}
        if time_range:
            params["time_range"] = time_range
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT, headers={"User-Agent": _UA}) as c:
                r = await c.get(f"{base}/search", params=params)
            r.raise_for_status()
            results = r.json().get("results", [])
        except (httpx.HTTPError, ValueError) as e:
            return f"Error: SearXNG at {base} failed: {e}"
        if not results:
            return "No results."
        return _cap_search_output("\n\n".join(
            f"Title: {x.get('title', '')}\nURL: {x.get('url', '')}\nSnippet: {x.get('content', '')}" for x in results[:10]
        ))

    @server.tool()
    async def web_url_read(url: str, startChar: int = 0, maxLength: int = MAX_CHARS) -> str:
        """Read a web page as text. Long pages come in pieces: pass startChar to read on."""
        return await read_url(url, startChar, maxLength)

    return server


# -- Tavily -----------------------------------------------------------------------


def tavily_server() -> FastMCP:
    server = FastMCP("tavily")
    key = os.environ.get("TAVILY_API_KEY", "")

    async def call(path: str, body: dict[str, Any]) -> dict[str, Any] | str:
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT * 2, headers={"Authorization": f"Bearer {key}"}) as c:
                r = await c.post(f"https://api.tavily.com/{path}", json=body)
        except httpx.HTTPError as e:
            return f"Error: Tavily failed: {e}"
        if r.status_code >= 400:
            return f"Error: Tavily returned HTTP {r.status_code}: {r.text[:300]}"
        return r.json()

    @server.tool()
    async def tavily_search(query: str, max_results: int = 5, search_depth: str = "basic", topic: str = "general",
                      time_range: str = "", include_domains: list[str] | None = None,
                      exclude_domains: list[str] | None = None) -> str:
        """Search the web. search_depth: basic or advanced; topic: general or news; time_range: "", day, week, month or year."""
        body: dict[str, Any] = {"query": query, "max_results": max_results, "search_depth": search_depth, "topic": topic}
        if time_range:
            body["time_range"] = time_range
        if include_domains:
            body["include_domains"] = include_domains
        if exclude_domains:
            body["exclude_domains"] = exclude_domains
        data = await call("search", body)
        if isinstance(data, str):
            return data
        results = data.get("results", [])
        if not results:
            return "No results."
        return _cap_search_output("\n\n".join(
            f"Title: {x.get('title', '')}\nURL: {x.get('url', '')}\nContent: {x.get('content', '')}" for x in results
        ))

    @server.tool()
    async def tavily_extract(urls: list[str], extract_depth: str = "basic") -> str:
        """Read the text of one or more public web pages (not local or private addresses)."""

        def why(u: str) -> str | None:
            # Tavily fetches from its own servers: a local address is sent to
            # them for nothing (they can't reach it) and leaks it.
            if _private(u):
                return ("a local or private address, which Tavily (a remote service) can't reach; "
                        "it was not sent. Open it with the browser tool instead")
            return _blocked(u)

        refused = [f"{u}: {reason}" for u in urls if (reason := why(u))]
        urls = [u for u in urls if not why(u)]
        parts = [f"Error: {r}." for r in refused]
        if urls:
            data = await call("extract", {"urls": urls, "extract_depth": extract_depth})
            if isinstance(data, str):
                return data
            for x in data.get("results", []):
                raw = x.get("raw_content") or ""
                more = f"\n\n[Truncated: {len(raw)} characters in all.]" if len(raw) > MAX_CHARS else ""
                parts.append(f"# {x.get('url', '')}\n\n{raw[:MAX_CHARS]}{more}")
            for x in data.get("failed_results", []):
                parts.append(f"Error: {x.get('url', '')}: {x.get('error', 'failed')}")
        return "\n\n".join(parts) or "Nothing to read."

    return server


def main() -> None:
    which = sys.argv[1] if len(sys.argv) > 1 else ""
    servers = {"searxng": searxng_server, "tavily": tavily_server}
    if which not in servers:
        sys.exit("usage: python -m pos.servers.web searxng|tavily")
    servers[which]().run("stdio")


if __name__ == "__main__":
    main()
