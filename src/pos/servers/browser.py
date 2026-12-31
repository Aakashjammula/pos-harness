"""The browser connector: a real browser the agent can drive.

    python -m pos.servers.browser [--headed]
    python -m pos.servers.browser --login [URL]   # sign in once, by hand

Replaces `npx @playwright/mcp`, keeping its tool names and arguments, with
Playwright's Python package -- so it needs no Node.js. It uses a browser
already on this machine (Edge or Chrome on Windows and macOS, Chromium or
Chrome on Linux, or PLAYWRIGHT_BROWSER_PATH), and Playwright's own Chromium
only if it was installed (`playwright install chromium`).

A snapshot is the page's text in reading order, with every control the
agent can use tagged `[e12 button "Sign in"]`; clicks and typing name a
control by that ref. pos's own address can't be opened: a page could
otherwise drive pos's UI.

Sign-ins are kept: the browser runs on a profile of its own in pos's data
folder (POS_BROWSER_PROFILE, set by mcp.py), so cookies survive restarts
and a scheduled job stays logged in. `--login` opens that profile in a
window to sign in by hand; it needs the agent's browser closed first, as
Chromium lets one process at a time use a profile. While the profile is
taken, the agent's browser starts with a fresh one instead.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mcp.server.fastmcp import FastMCP

# Characters of page text per snapshot (about 1,250 tokens; a small local
# model's whole window may be 32K). After a click or typing, less: see `brief`.
MAX_CHARS = 5_000
BRIEF_TEXT_CHARS = 1_500
# Controls listed after an action: a menu-heavy page has hundreds.
BRIEF_CONTROLS_CHARS = 3_000
TIMEOUT_MS = 10_000
PROFILE_ENV = "POS_BROWSER_PROFILE"

# Tags each visible control with data-pos-ref and returns the page as text.
_SNAPSHOT_JS = r"""
() => {
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'SVG', 'HEAD']);
  const CONTROL = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=link],' +
    '[role=checkbox],[role=radio],[role=tab],[role=menuitem],[role=option],[role=switch],[role=combobox],' +
    '[contenteditable=""],[contenteditable=true]';
  const BLOCK = new Set(['P', 'DIV', 'SECTION', 'ARTICLE', 'MAIN', 'HEADER', 'FOOTER', 'NAV', 'LI', 'TR', 'BR',
    'TABLE', 'UL', 'OL', 'PRE', 'BLOCKQUOTE', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'FORM', 'FIELDSET', 'DIALOG']);
  document.querySelectorAll('[data-pos-ref]').forEach(e => e.removeAttribute('data-pos-ref'));
  let n = 0;
  const out = [];
  const visible = el => {
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none';
  };
  const role = el => el.getAttribute('role') || ({A: 'link', BUTTON: 'button', SELECT: 'select',
    TEXTAREA: 'textbox', SUMMARY: 'button'}[el.tagName]) ||
    (el.tagName === 'INPUT' ? ({checkbox: 'checkbox', radio: 'radio', submit: 'button', button: 'button',
      search: 'searchbox'}[el.type] || 'textbox') : 'textbox');
  const name = el => (el.getAttribute('aria-label') || el.innerText || el.value || el.placeholder ||
    el.getAttribute('title') || el.getAttribute('alt') || el.name || '').replace(/\s+/g, ' ').trim().slice(0, 80);
  const walk = node => {
    if (node.nodeType === Node.TEXT_NODE) {
      const t = node.textContent.replace(/\s+/g, ' ');
      if (t.trim()) out.push(t);
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE || SKIP.has(node.tagName.toUpperCase())) return;
    if (!visible(node) && node.tagName !== 'BODY') return;
    if (node.matches(CONTROL)) {
      const ref = 'e' + (++n);
      node.setAttribute('data-pos-ref', ref);
      let extra = '';
      if (node.tagName === 'SELECT') {
        // Its innerText is every option run together; say what is picked and what can be.
        const label = node.getAttribute('aria-label') || (node.labels && node.labels[0] && node.labels[0].innerText) ||
          node.name || '';
        const opts = Array.from(node.options).map(o => o.text.trim()).filter(Boolean);
        const picked = node.selectedOptions[0] ? node.selectedOptions[0].text.trim() : '';
        const list = opts.slice(0, 20).join(' | ') + (opts.length > 20 ? ` | (+${opts.length - 20} more)` : '');
        out.push(` [${ref} select "${label.replace(/\s+/g, ' ').trim().slice(0, 80)}" value="${picked.slice(0, 60)}" ` +
          `options: ${list}] `);
        return;
      }
      if (node.type === 'checkbox' || node.type === 'radio') extra = node.checked ? ' checked' : '';
      else if ('value' in node && node.value && node.tagName !== 'BUTTON') extra = ` value="${String(node.value).slice(0, 60)}"`;
      out.push(` [${ref} ${role(node)} "${name(node)}"${extra}] `);
      return;
    }
    const tag = node.tagName.toUpperCase();
    if (BLOCK.has(tag)) out.push('\n');
    if (/^H[1-6]$/.test(tag)) out.push('#'.repeat(+tag[1]) + ' ');
    if (tag === 'LI') out.push('- ');
    for (const child of node.shadowRoot ? node.shadowRoot.childNodes : node.childNodes) walk(child);
    if (tag === 'IMG' && node.alt) out.push(`[image: ${node.alt}]`);
    if (BLOCK.has(tag)) out.push('\n');
  };
  walk(document.body || document.documentElement);
  return out.join('').split('\n').map(l => l.trim()).filter((l, i, a) => l || (a[i - 1] || '')).join('\n').trim();
}
"""


def find_browser() -> dict[str, Any]:
    """launch() arguments for a browser on this machine; {} for Playwright's own."""
    path = os.environ.get("PLAYWRIGHT_BROWSER_PATH", "").strip()
    if path:
        return {"executable_path": path}
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "microsoft-edge"):
        if found := shutil.which(name):
            return {"executable_path": found}
    if sys.platform == "darwin":
        for app in ("Google Chrome", "Microsoft Edge", "Chromium"):
            exe = Path(f"/Applications/{app}.app/Contents/MacOS/{app}")
            if exe.exists():
                return {"executable_path": str(exe)}
    if sys.platform == "win32":
        return {"channel": "msedge"}  # part of Windows
    return {}


def profile_dir() -> Path | None:
    """The browser profile to keep sign-ins in, or None for none."""
    path = os.environ.get(PROFILE_ENV, "").strip()
    return Path(path) if path else None


def default_profile_dir() -> Path:
    """The profile pos's browser uses: POS_BROWSER_PROFILE, else the data folder's."""
    from pos import db

    return profile_dir() or Path(db.DB_DIR) / "browser-profile"


class Browser:
    """One browser, started on the first call and kept for the session."""

    def __init__(self, headed: bool, blocked: set[tuple[str, int]], profile: Path | None = None) -> None:
        self.headed = headed
        self.blocked = blocked
        self.profile = profile
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self.page: Any = None

    async def ensure(self) -> Any:
        if self.page is not None and not self.page.is_closed():
            return self.page
        if self._context is None:
            try:
                from playwright.async_api import async_playwright
            except ImportError:
                raise RuntimeError("The browser isn't installed: run `uv sync` (pip: `pip install pos-harness[browser]`).") from None

            self._pw = await async_playwright().start()
            try:
                self._context = await self._open_profile()
                if self._context is None:
                    self._browser = await self._pw.chromium.launch(headless=not self.headed, **find_browser())
                    self._context = await self._browser.new_context()
            except Exception as e:  # noqa: BLE001 -- any launch failure gets the same advice
                await self._pw.stop()
                self._pw = None
                raise RuntimeError(
                    "No browser could be started. Install Chrome, Chromium or Edge, set PLAYWRIGHT_BROWSER_PATH, "
                    f"or run `uv run playwright install chromium`. ({str(e).splitlines()[0]})"
                ) from None
            await self._context.route("**/*", self._guard)
        pages = self._context.pages
        self.page = pages[-1] if pages else await self._context.new_page()
        return self.page

    async def _open_profile(self) -> Any:
        """A context on the saved profile, or None to use a fresh one."""
        if self.profile is None:
            return None
        try:
            self.profile.mkdir(parents=True, exist_ok=True)
            return await self._pw.chromium.launch_persistent_context(
                str(self.profile), headless=not self.headed, **find_browser()
            )
        except Exception as e:  # noqa: BLE001 -- in use (--login is open), or unreadable
            print(f"pos browser: saved profile unavailable, using a fresh one ({str(e).splitlines()[0]})",
                  file=sys.stderr)
            return None

    def _is_blocked(self, url: str) -> bool:
        parts = urlsplit(url)
        host = (parts.hostname or "").strip("[]").rstrip(".").lower()
        port = parts.port or (443 if parts.scheme == "https" else 80)
        for b_host, b_port in self.blocked:
            if port != b_port:
                continue
            if host == b_host or (_is_local_host(b_host) and _is_local_host(host)):
                return True
        return False

    async def _guard(self, route: Any) -> None:
        url = route.request.url
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or self._is_blocked(url):
            await route.abort("blockedbyclient")
        else:
            await route.continue_()

    async def close(self) -> None:
        for thing in (self._context, self._browser):
            if thing is not None:
                try:
                    await thing.close()
                except Exception:  # noqa: BLE001 -- already gone
                    pass
        if self._pw is not None:
            await self._pw.stop()
        self._pw = self._browser = self._context = self.page = None

    async def _read(self) -> tuple[Any, str]:
        page = await self.ensure()
        try:
            return page, await page.evaluate(_SNAPSHOT_JS)
        except Exception as e:  # noqa: BLE001 -- e.g. navigating mid-snapshot
            return page, f"(could not read the page: {str(e).splitlines()[0]})"

    async def snapshot(self) -> str:
        page, text = await self._read()
        if len(text) > MAX_CHARS:
            text = text[:MAX_CHARS] + "\n[Truncated.]"
        return f"Page URL: {page.url}\nPage title: {await page.title()}\n\n{text}"

    async def brief(self) -> str:
        """The page after an action, short: the start of its text and its
        controls. The whole page after every click filled a small model's
        context with copies of the same page."""
        page, text = await self._read()
        start = text[:BRIEF_TEXT_CHARS] + ("…" if len(text) > BRIEF_TEXT_CHARS else "")
        parts = [f"Page URL: {page.url}", f"Page title: {await page.title()}", "", start]
        controls = "\n".join(_CONTROL.findall(text))
        if controls:
            if len(controls) > BRIEF_CONTROLS_CHARS:
                controls = controls[:BRIEF_CONTROLS_CHARS].rsplit("\n", 1)[0] + "\n[More controls: see browser_snapshot.]"
            parts += ["", "Controls:", controls]
        parts += ["", "(Short view: call browser_snapshot for the full page.)"]
        return "\n".join(parts)

    async def control(self, ref: str) -> Any:
        page = await self.ensure()
        loc = page.locator(f'[data-pos-ref="{ref}"]')
        if await loc.count() == 0:
            raise ValueError(f"No control {ref} on the page; take a new browser_snapshot.")
        return loc.first


# A control as the snapshot tags it: [e12 button "Sign in"], maybe with a value.
_CONTROL = re.compile(r'\[e\d+ [a-z]+ "[^\n]*?\]')


async def fill_or_select(loc: Any, text: str) -> bool:
    """Types `text` into a field, or picks it in a <select> -- which fill()
    refuses ("Element is not an <input>"). An option is matched by its
    label, then its value. False when the select has no such option."""
    if await loc.evaluate("e => e.tagName") != "SELECT":
        await loc.fill(text, timeout=TIMEOUT_MS)
        return True
    for key in ("label", "value"):
        try:
            await loc.select_option(**{key: text}, timeout=TIMEOUT_MS // 5)
            return True
        except Exception:  # noqa: BLE001 -- no option by that label: try its value
            continue
    return False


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


def _blocked_origins() -> set[tuple[str, int]]:
    out = set()
    for origin in filter(None, os.environ.get("POS_BLOCKED_ORIGINS", "").split(";")):
        o = urlsplit(origin)
        host = (o.hostname or "").strip("[]").rstrip(".").lower()
        port = o.port or (443 if o.scheme == "https" else 80)
        out.add((host, port))
    return out


def browser_server(headed: bool = False) -> FastMCP:
    server = FastMCP("playwright")
    b = Browser(headed, _blocked_origins(), profile_dir())

    async def after(action: str) -> str:
        return f"{action}\n\n{await b.brief()}"

    @server.tool()
    async def browser_navigate(url: str) -> str:
        """Open a URL in the browser and return its page snapshot (no need to call browser_snapshot after)."""
        target = url.strip()
        parts = urlsplit(target)
        if parts.scheme not in ("http", "https"):
            return "Error: only http and https URLs can be opened."
        if b._is_blocked(target):
            return "Error: pos's own address can't be opened."
        page = await b.ensure()
        try:
            await page.goto(target, timeout=TIMEOUT_MS * 3, wait_until="domcontentloaded")
        except Exception as e:  # noqa: BLE001
            return f"Error: could not open {url}: {str(e).splitlines()[0]}"
        return await b.snapshot()

    @server.tool()
    async def browser_snapshot() -> str:
        """Read the current page: its text, with each control tagged by a ref to click or type into."""
        return await b.snapshot()

    @server.tool()
    async def browser_click(element: str, ref: str, doubleClick: bool = False) -> str:
        """Click a control. element: what it is, in words; ref: its ref from the snapshot."""
        loc = await b.control(ref)
        await (loc.dblclick if doubleClick else loc.click)(timeout=TIMEOUT_MS)
        await (await b.ensure()).wait_for_load_state("domcontentloaded")
        return await after(f"Clicked {element}.")

    @server.tool()
    async def browser_type(element: str, ref: str, text: str, submit: bool = False) -> str:
        """Type into a field, replacing what is there; submit presses Enter after.
        For a select (dropdown), text is the option to pick, as listed in the snapshot."""
        loc = await b.control(ref)
        if not await fill_or_select(loc, text):
            return f"Error: {element} has no option {text!r}; pick one listed in the snapshot."
        if submit:
            await loc.press("Enter")
            await (await b.ensure()).wait_for_load_state("domcontentloaded")
        return await after(f"Typed into {element}.")

    @server.tool()
    async def browser_press_key(key: str) -> str:
        """Press a key, e.g. Enter, Escape, ArrowDown, Control+A."""
        await (await b.ensure()).keyboard.press(key)
        return await after(f"Pressed {key}.")

    @server.tool()
    async def browser_wait_for(time: float | None = None, text: str | None = None, textGone: str | None = None) -> str:
        """Wait some seconds, or until text appears or disappears, and return the page snapshot."""
        page = await b.ensure()
        if text:
            await page.get_by_text(text).first.wait_for(state="visible", timeout=TIMEOUT_MS * 3)
        if textGone:
            await page.get_by_text(textGone).first.wait_for(state="hidden", timeout=TIMEOUT_MS * 3)
        if time:
            await page.wait_for_timeout(min(time, 30) * 1000)
        return await b.snapshot()

    @server.tool()
    async def browser_navigate_back() -> str:
        """Go back to the previous page and return its page snapshot."""
        await (await b.ensure()).go_back()
        return await b.snapshot()

    @server.tool()
    async def browser_tabs(action: str = "list", index: int | None = None) -> str:
        """Tabs: action is list, new, close (index, or the current one) or select (index)."""
        await b.ensure()
        pages = b._context.pages
        if action == "new":
            b.page = await b._context.new_page()
        elif action == "select" and index is not None and 0 <= index < len(pages):
            b.page = pages[index]
            await b.page.bring_to_front()
        elif action == "close":
            target = pages[index] if index is not None and 0 <= index < len(pages) else b.page
            await target.close()
            b.page = None
            await b.ensure()
        pages = b._context.pages
        lines = [f"{i}: {'(current) ' if p is b.page else ''}{await p.title()} {p.url}" for i, p in enumerate(pages)]
        return "\n".join(lines)

    @server.tool()
    async def browser_close() -> str:
        """Close the browser."""
        await b.close()
        return "Browser closed."

    return server


async def login(url: str = "about:blank", profile: Path | None = None) -> None:
    """Opens the saved profile in a window; returns when it is closed."""
    from playwright.async_api import async_playwright

    profile = profile or default_profile_dir()
    profile.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as pw:
        try:
            context = await pw.chromium.launch_persistent_context(str(profile), headless=False, **find_browser())
        except Exception as e:  # noqa: BLE001
            sys.exit(f"Could not open the browser profile {profile} (is pos's browser still open? "
                     f"Ask the agent to close it, or stop pos): {str(e).splitlines()[0]}")
        closed = asyncio.Event()
        context.on("close", lambda *_: closed.set())
        page = context.pages[0] if context.pages else await context.new_page()
        if url != "about:blank":
            await page.goto(url)
        print(f"Sign in, then close the window. Profile: {profile}")
        await closed.wait()


def main() -> None:
    args = sys.argv[1:]
    if "--login" in args:
        rest = [a for a in args if not a.startswith("--")]
        asyncio.run(login(rest[0] if rest else "about:blank"))
        return
    browser_server(headed="--headed" in args).run("stdio")


if __name__ == "__main__":
    main()
