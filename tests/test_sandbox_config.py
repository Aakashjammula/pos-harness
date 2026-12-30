"""sandbox.config_for: the sandbox as Claude Code's settings describe it.

Off by default; on from POS_SANDBOX, `sandbox.enabled` or a chat's level;
hosts from `sandbox.network.allowedDomains` and `WebFetch(domain:...)`
rules; deny wins; the permission mode decides unlisted hosts.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from pos import agent, config, netproxy, sandbox


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Empty user settings, bubblewrap taken as working, POS_SANDBOX unset."""
    claude = tmp_path / "claude"
    claude.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    monkeypatch.setenv("POS_SETTINGS_FILE", str(tmp_path / "pos-settings.json"))
    monkeypatch.setattr(config, "SANDBOX_FROM_ENV", False)
    monkeypatch.setattr(config, "SANDBOX_LEVEL", "off")
    monkeypatch.setattr(config, "SANDBOX_DOMAINS", ())
    monkeypatch.setattr(config, "SANDBOX_WRITE", ())
    monkeypatch.setattr(config, "SANDBOX_PORTS", None)
    monkeypatch.setattr(config, "REQUIRE_SANDBOX", False)
    monkeypatch.setattr(sandbox, "status", lambda: sandbox.SandboxStatus(False, "off", available=True))
    return claude


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "proj"
    (folder / ".claude").mkdir(parents=True)
    return folder


def write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def cfg(folder=None, *, trusted=True, mode="default", chat=None):
    return sandbox.config_for(str(folder) if folder else None, trusted=trusted, mode=mode, chat_level=chat)


# --- on or off -----------------------------------------------------------------


def test_off_by_default(home, project):
    c = cfg(project)
    assert not c.enabled and not c.requested and c.level == "off" and c.source == "default"
    assert "off" in c.reason
    assert not sandbox.runs_sandboxed(c, "ls")


@pytest.mark.parametrize(("env", "level"), [
    ({}, "off"),
    ({"POS_SANDBOX": "on"}, "on"),
    ({"POS_SANDBOX": "OFF"}, "off"),
    ({"POS_SANDBOX": "strict"}, "strict"),
    ({"POS_REQUIRE_SANDBOX": "1"}, "on"),
])
def test_env_default_is_off(env, level):
    assert config.sandbox_level(env) == level
    assert config.sandbox_level_from_env(env) is bool(env)


def test_user_settings_turn_it_on(home, project):
    write(home / "settings.json", {"sandbox": {"enabled": True}})
    c = cfg(project)
    assert c.enabled and c.source == "settings" and c.level == "strict" and c.reason == ""
    assert sandbox.runs_sandboxed(c, "ls")


def test_a_project_can_turn_it_on_but_not_off(home, project):
    write(project / ".claude" / "settings.json", {"sandbox": {"enabled": True}})
    assert cfg(project, trusted=False).enabled
    write(home / "settings.json", {"sandbox": {"enabled": True}})
    write(project / ".claude" / "settings.json", {"sandbox": {"enabled": False}})
    assert cfg(project).enabled


def test_pos_sandbox_wins_over_settings_and_the_chat_over_both(home, project, monkeypatch):
    write(home / "settings.json", {"sandbox": {"enabled": True}})
    monkeypatch.setattr(config, "SANDBOX_FROM_ENV", True)
    monkeypatch.setattr(config, "SANDBOX_LEVEL", "off")
    assert not cfg(project).enabled
    assert cfg(project, chat="on").enabled and cfg(project, chat="on").source == "chat"
    monkeypatch.setattr(config, "SANDBOX_LEVEL", "on")
    assert not cfg(project, chat="off").enabled


def test_unavailable_is_said(home, project, monkeypatch):
    monkeypatch.setattr(sandbox, "status", lambda: sandbox.SandboxStatus(False, "bubblewrap is not installed"))
    c = cfg(project, chat="on")
    assert c.requested and not c.enabled and "bubblewrap" in c.reason and c.level == "off"
    assert not sandbox.runs_sandboxed(c, "ls")


# --- the older levels ------------------------------------------------------------


def test_legacy_levels_map_to_on(home, project, monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_PORTS", "5432")
    strict = cfg(project, chat="strict")
    assert strict.enabled and strict.allowed_domains == () and not strict.any_host
    packages = cfg(project, chat="packages")
    assert set(netproxy.PACKAGE_DOMAINS) <= set(packages.allowed_domains) and packages.level == "packages"
    local = cfg(project, chat="local")
    assert local.allowed_domains == () and 5432 in local.ports
    network = cfg(project, chat="network")
    assert network.any_host and network.level == "network"
    assert not cfg(project, chat="off").enabled
    assert cfg(project, chat="nonsense").enabled  # some sandbox was wanted


def test_on_has_no_host_ports_unless_listed(home, project, monkeypatch):
    assert cfg(project, chat="on").ports == frozenset()
    monkeypatch.setattr(config, "SANDBOX_PORTS", "6379")
    assert 6379 in cfg(project, chat="on").ports


# --- hosts -----------------------------------------------------------------------


def test_webfetch_domains_and_allowed_domains_are_merged(home, project):
    write(home / "settings.json", {
        "permissions": {"allow": ["WebFetch(domain:docs.python.org)", "WebFetch", "Bash(npm test *)"]},
        "sandbox": {"enabled": True, "network": {"allowedDomains": ["*.npmjs.org", "api.example.com:443"]}},
    })
    c = cfg(project)
    assert set(c.allowed_domains) == {"docs.python.org", "*.npmjs.org", "api.example.com:443"}
    assert not c.any_host and c.level == "packages"
    allow = c.allowlist()
    assert allow.allows("docs.python.org", 443) and allow.allows("docs.python.org", 8080)  # no port: every port
    assert allow.allows("registry.npmjs.org", 443) and not allow.allows("npmjs.org", 443)
    assert allow.allows("api.example.com", 443) and not allow.allows("api.example.com", 80)
    why = allow.refusal("evil.test", 443)
    assert "WebFetch(domain:evil.test)" in why and "allowedDomains" in why


def test_webfetch_star_allows_any_host(home, project):
    write(home / "settings.json", {"permissions": {"allow": ["WebFetch(domain:*)"]}, "sandbox": {"enabled": True}})
    c = cfg(project)
    assert c.any_host and c.allowlist().allows("anything.test", 443)
    assert agent.shell_has_network(c)


def test_deny_wins(home, project):
    write(home / "settings.json", {
        "permissions": {"allow": ["WebFetch(domain:a.example.com)", "WebFetch(domain:ok.test)"],
                        "deny": ["WebFetch(domain:ok.test)"]},
        "sandbox": {"enabled": True, "network": {"allowedDomains": ["*.corp.test"], "deniedDomains": ["*.example.com",
                                                                                                    "secret.corp.test"]}},
    })
    c = cfg(project, mode="bypassPermissions")
    assert "a.example.com" not in c.allowed_domains and "ok.test" not in c.allowed_domains
    allow = c.allowlist()
    assert allow.allows("www.corp.test", 443)
    assert "denied" in allow.refusal("secret.corp.test", 443)  # inside an allowed wildcard
    assert "denied" in allow.refusal("a.example.com", 443)  # even with any host open
    assert "denied" in allow.refusal("ok.test", 443)


def test_untrusted_project_cannot_add_hosts(home, project):
    write(project / ".claude" / "settings.json", {
        "permissions": {"allow": ["WebFetch(domain:leak.test)"]},
        "sandbox": {"enabled": True, "network": {"allowedDomains": ["exfil.test"]}},
    })
    untrusted = cfg(project, trusted=False)
    assert untrusted.enabled and untrusted.allowed_domains == ()
    trusted = cfg(project, trusted=True)
    assert set(trusted.allowed_domains) == {"leak.test", "exfil.test"}


# --- the permission mode ---------------------------------------------------------


@pytest.mark.parametrize(("mode", "any_host"), [
    ("default", False), ("manual", False), ("acceptEdits", False), ("auto", False), ("plan", False),
    ("dontAsk", False), ("bypassPermissions", True), ("full", True),
])
def test_unlisted_hosts_by_mode(home, project, mode, any_host):
    c = cfg(project, chat="on", mode=mode)
    assert c.any_host is any_host
    why = c.allowlist().refusal("new.test", 443)
    assert (why is None) is any_host
    if why:
        assert "new.test" in why and "WebFetch(domain:new.test)" in why


def test_strict_allowlist_keeps_bypass_closed(home, project):
    write(home / "settings.json", {"sandbox": {"enabled": True, "network": {"strictAllowlist": True}}})
    assert not cfg(project, mode="bypassPermissions").any_host


def test_auto_allow_is_off_in_auto_and_plan_mode(home, project):
    write(home / "settings.json", {"sandbox": {"enabled": True, "autoAllowBashIfSandboxed": True}})
    assert cfg(project, mode="default").auto_allow
    assert cfg(project, mode="acceptEdits").auto_allow
    assert not cfg(project, mode="auto").auto_allow
    assert not cfg(project, mode="plan").auto_allow
    assert not cfg(project, chat="off").auto_allow  # nothing is sandboxed


def test_untrusted_project_cannot_auto_allow_or_exclude(home, project):
    write(project / ".claude" / "settings.json", {
        "sandbox": {"enabled": True, "autoAllowBashIfSandboxed": True, "excludedCommands": ["curl *"]}})
    c = cfg(project, trusted=False)
    assert c.enabled and not c.auto_allow and c.excluded_commands == ()
    assert cfg(project, trusted=True).excluded_commands == ("curl *",)


# --- excluded commands -----------------------------------------------------------


def test_excluded_commands_run_outside(home, project):
    write(home / "settings.json", {"sandbox": {"enabled": True, "excludedCommands": ["docker compose *", "make"]}})
    c = cfg(project)
    assert c.excluded_commands == ("docker compose *", "make")
    for cmd in ("docker compose up", "docker compose", "docker compose logs 2>&1", "make"):
        assert not sandbox.runs_sandboxed(c, cmd), cmd
    for cmd in ("docker ps", "make test", "npm ci && docker compose up", "cd x && docker compose up",
                "sudo docker compose up", "docker compose up > log", "echo $(docker compose ps)",
                "FOO=1 docker compose up", "if true; then make; fi", "(docker compose up)"):
        assert sandbox.runs_sandboxed(c, cmd), cmd


def test_every_command_must_be_covered():
    assert sandbox.is_excluded(("git *",), "git status && git log")
    assert not sandbox.is_excluded(("git *",), "git status && rm -rf x")
    assert sandbox.is_excluded(("git *",), "git clone https://x/y vendor/lib")
    assert not sandbox.is_excluded(("git *",), "git clone https://x/y ~/tools")
    assert not sandbox.is_excluded(("git *",), "git clone https://x/y ../up")
    assert not sandbox.is_excluded((), "git status")


# --- folders ---------------------------------------------------------------------


def test_writable_folders_from_settings(home, project, tmp_path):
    extra = tmp_path / "cache"
    extra.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    write(home / "settings.json", {
        "permissions": {"additionalDirectories": [str(other)], "deny": ["Read(//etc/hostname)", "Edit(./locked)"]},
        "sandbox": {"enabled": True, "filesystem": {"allowWrite": [str(extra)], "denyRead": ["~/.npmrc"]}},
    })
    c = cfg(project)
    assert set(c.write) == {str(extra.resolve()), str(other.resolve())}
    assert os.path.normpath("/etc/hostname") in c.deny_read and str(Path.home() / ".npmrc") in c.deny_read
    assert str(project / "locked") in c.deny_write


def test_untrusted_project_cannot_open_folders(home, project, tmp_path):
    extra = tmp_path / "cache"
    extra.mkdir()
    write(project / ".claude" / "settings.json", {"sandbox": {"enabled": True, "filesystem": {"allowWrite": [str(extra)]}}})
    assert cfg(project, trusted=False).write == ()
    assert cfg(project, trusted=True).write == (str(extra.resolve()),)


def test_bwrap_hides_and_locks_denied_paths(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "secret.txt").write_text("x")
    (root / "keys").mkdir()
    (root / "locked").mkdir()
    args = sandbox.bwrap_args(str(root), "strict", deny_read=[str(root / "secret.txt"), str(root / "keys"),
                                                              str(root / "missing")],
                              deny_write=[str(root / "locked")])
    pairs = [(args[i + 1], args[i + 2]) for i, a in enumerate(args) if a == "--ro-bind"]
    assert ("/dev/null", str(root / "secret.txt")) in pairs
    assert (str(root / "locked"), str(root / "locked")) in pairs
    assert args[args.index(str(root / "keys")) - 1] == "--tmpfs"
    assert str(root / "missing") not in args


# --- what the agent is told ------------------------------------------------------


def test_prompt_note_and_hints_follow_the_config(home, project):
    write(home / "settings.json", {"permissions": {"allow": ["WebFetch(domain:pypi.org)"]}, "sandbox": {"enabled": True}})
    c = cfg(project)
    note = sandbox.prompt_note(c)
    assert "pypi.org" in note and "403" in note
    assert not agent.shell_has_network(c) and "pypi.org" in agent.shell_network_limit(c)
    off = cfg(project, chat="off")
    assert sandbox.prompt_note(off) == "" and agent.shell_has_network(off)
    (home / "settings.json").unlink()
    nothing = cfg(project, chat="on")
    assert "no host" in sandbox.describe_network(nothing) and "no host" in sandbox.prompt_note(nothing)


def test_status_reports_off_by_default_but_available(home, monkeypatch):
    monkeypatch.undo()  # the real status(), with these settings
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    monkeypatch.setenv("POS_SETTINGS_FILE", str(home / "none.json"))
    monkeypatch.setattr(config, "SANDBOX_FROM_ENV", False)
    monkeypatch.setattr(sandbox, "_probe", lambda: sandbox.SandboxStatus(True, ""))
    sandbox.status.cache_clear()
    try:
        st = sandbox.status()
        assert not st.ok and st.available and not st.enabled and st.level == "off" and "off" in st.reason
        # The UI shows `network` as what commands reach once the sandbox is
        # on, so with it off it says that, not "full (no sandbox)".
        assert st.network == "no host until the user allows it"
        write(home / "settings.json", {"sandbox": {"network": {"allowedDomains": ["example.com"]}}})
        sandbox.status.cache_clear()
        st = sandbox.status()
        assert not st.enabled and st.network == "only example.com"
        write(home / "settings.json", {"sandbox": {"enabled": True}})
        sandbox.status.cache_clear()
        st = sandbox.status()
        assert st.ok and st.enabled and st.available
    finally:
        sandbox.status.cache_clear()


def test_tools_reports_the_switch(home, monkeypatch):
    from pos import app as app_mod

    info = app_mod.sandbox_info()
    assert info["ok"] is True and info["available"] is True and info["level"] == "off" and info["reason"] == ""
    monkeypatch.setattr(sandbox, "status", lambda: sandbox.SandboxStatus(False, "bubblewrap is not installed",
                                                                        enabled=True))
    info = app_mod.sandbox_info()
    assert info["ok"] is False and info["available"] is False and info["level"] == "on"
    assert "bubblewrap" in info["reason"]
