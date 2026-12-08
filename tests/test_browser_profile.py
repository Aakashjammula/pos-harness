"""The browser connector's saved profile and short views, with a fake Playwright."""

from __future__ import annotations

import asyncio
import sys
import types

from pos.servers import browser


class _Context:
    def __init__(self) -> None:
        self.pages: list = []

    async def route(self, *a): ...

    async def new_page(self):
        page = types.SimpleNamespace(is_closed=lambda: False)
        self.pages.append(page)
        return page

    async def close(self): ...


class _Chromium:
    def __init__(self, profile_fails: bool) -> None:
        self.profile_fails = profile_fails
        self.calls: list[tuple] = []

    async def launch_persistent_context(self, user_data_dir, **kw):
        self.calls.append(("persistent", user_data_dir, kw["headless"]))
        if self.profile_fails:
            raise RuntimeError("ProcessSingleton: profile in use")
        return _Context()

    async def launch(self, **kw):
        self.calls.append(("launch", None, kw["headless"]))
        chromium = self

        class B:
            async def new_context(self):
                chromium.calls.append(("fresh context", None, None))
                return _Context()

            async def close(self): ...

        return B()


def _fake_playwright(monkeypatch, profile_fails=False) -> _Chromium:
    chromium = _Chromium(profile_fails)

    class PW:
        def __init__(self):
            self.chromium = chromium

        async def start(self):
            return self

        async def stop(self): ...

    module = types.ModuleType("playwright.async_api")
    module.async_playwright = PW
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.async_api", module)
    monkeypatch.setattr(browser, "find_browser", lambda: {})
    return chromium


def test_the_browser_runs_on_the_saved_profile(monkeypatch, tmp_path):
    chromium = _fake_playwright(monkeypatch)
    profile = tmp_path / "browser-profile"
    b = browser.Browser(False, set(), profile)
    asyncio.run(b.ensure())
    assert chromium.calls == [("persistent", str(profile), True)]
    assert profile.is_dir()


def test_visible_browser_uses_the_same_profile(monkeypatch, tmp_path):
    chromium = _fake_playwright(monkeypatch)
    asyncio.run(browser.Browser(True, set(), tmp_path / "p").ensure())
    assert chromium.calls == [("persistent", str(tmp_path / "p"), False)]


def test_a_profile_in_use_falls_back_to_a_fresh_one(monkeypatch, tmp_path):
    chromium = _fake_playwright(monkeypatch, profile_fails=True)
    b = browser.Browser(False, set(), tmp_path / "p")
    asyncio.run(b.ensure())
    assert [c[0] for c in chromium.calls] == ["persistent", "launch", "fresh context"]
    assert b.page is not None


def test_no_profile_means_a_fresh_context(monkeypatch):
    chromium = _fake_playwright(monkeypatch)
    asyncio.run(browser.Browser(False, set()).ensure())
    assert [c[0] for c in chromium.calls] == ["launch", "fresh context"]


def test_profile_comes_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.delenv(browser.PROFILE_ENV, raising=False)
    assert browser.profile_dir() is None
    monkeypatch.setenv(browser.PROFILE_ENV, str(tmp_path / "p"))
    assert browser.profile_dir() == tmp_path / "p"
    assert browser.default_profile_dir() == tmp_path / "p"


def test_short_view_lists_a_bounded_number_of_controls():
    controls = " ".join(f'[e{i} link "Menu item number {i}"]' for i in range(1, 600))
    text = "# Shop\n" + "intro " * 100 + "\n" + controls

    class Page:
        url = "https://example.com/"
        async def evaluate(self, js): return text
        async def title(self): return "Shop"
        def is_closed(self): return False

    b = browser.Browser(False, set())
    b.page = Page()
    brief = asyncio.run(b.brief())
    full = asyncio.run(b.snapshot())
    assert len(brief) < browser.BRIEF_TEXT_CHARS + browser.BRIEF_CONTROLS_CHARS + 300
    assert "[e1 link" in brief and "see browser_snapshot" in brief
    # Every listed control is whole.
    listed = brief.split("Controls:\n", 1)[1].split("\n[More controls")[0].splitlines()
    assert all(line.endswith('"]') for line in listed)
    print(f"brief {len(brief)} chars vs snapshot {len(full)} chars")
