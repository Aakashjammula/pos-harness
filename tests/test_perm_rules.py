"""Unit tests for the granular persistent permission rules engine (`pos.perm_rules`)."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from pos import perm_rules
from pos.perm_rules import (
    PermissionRule,
    add_rule,
    evaluate,
    list_rules,
    normalize_tool,
    parse_rule,
    remove_rule,
)


@pytest.fixture(autouse=True)
def _isolated_global_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point POS_PERMISSIONS_FILE at a per-test temp path so ~/.config/pos is never touched."""
    path = tmp_path / "global" / "permissions.json"
    monkeypatch.setenv("POS_PERMISSIONS_FILE", str(path))
    return path


class TestParseRule:
    def test_claude_style_bash_allow_and_deny(self) -> None:
        r_allow = parse_rule("Allow(Bash(pytest *))")
        assert r_allow == PermissionRule(action="allow", tool="execute", pattern="pytest *")
        assert r_allow.to_str() == "Allow(execute(pytest *))"

        r_deny = parse_rule("Deny(Bash(rm -rf *))")
        assert r_deny == PermissionRule(action="deny", tool="execute", pattern="rm -rf *")
        assert r_deny.to_str() == "Deny(execute(rm -rf *))"

    def test_claude_style_file_tools_and_bare_tools(self) -> None:
        r1 = parse_rule("Allow(edit_file(src/**))")
        assert r1 == PermissionRule(action="allow", tool="edit_file", pattern="src/**")

        r2 = parse_rule("Deny(read_file(.env*))")
        assert r2 == PermissionRule(action="deny", tool="read_file", pattern=".env*")

        r3 = parse_rule("Allow(execute)")
        assert r3 == PermissionRule(action="allow", tool="execute", pattern=None)
        assert r3.to_str() == "Allow(execute)"

        r4 = parse_rule("Deny(delete)")
        assert r4 == PermissionRule(action="deny", tool="delete", pattern=None)
        assert r4.to_str() == "Deny(delete)"

    def test_tool_alias_normalization(self) -> None:
        assert normalize_tool("Bash") == "execute"
        assert normalize_tool("bash") == "execute"
        assert normalize_tool("shell") == "execute"
        assert normalize_tool("Shell") == "execute"
        assert normalize_tool("Read") == "read_file"
        assert normalize_tool("Edit") == "edit_file"
        assert normalize_tool("Write") == "write_file"
        assert normalize_tool("delete") == "delete"
        assert normalize_tool("mcp__github__list_issues") == "mcp__github__list_issues"

        assert parse_rule("Allow(shell(git status*))").tool == "execute"
        assert parse_rule("Deny(Read(.env*))").tool == "read_file"
        assert parse_rule("Allow(Edit(src/**))").tool == "edit_file"
        assert parse_rule("Allow(Write(docs/*.md))").tool == "write_file"

    def test_nested_parentheses_and_case_insensitive_action(self) -> None:
        r = parse_rule('allow(Bash(python -c "print(1)"))')
        assert r.action == "allow"
        assert r.tool == "execute"
        assert r.pattern == 'python -c "print(1)"'

        empty_pat = parse_rule("DENY(execute())")
        assert empty_pat == PermissionRule(action="deny", tool="execute", pattern=None)

    def test_dict_format(self) -> None:
        r1 = parse_rule({"action": "allow", "tool": "Bash", "pattern": "pytest *"})
        assert r1 == PermissionRule(action="allow", tool="execute", pattern="pytest *")

        r2 = parse_rule({"action": "deny", "tool": "Read", "pattern": ".env*"})
        assert r2 == PermissionRule(action="deny", tool="read_file", pattern=".env*")

        r3 = parse_rule({"action": "deny", "tool": "delete"})
        assert r3 == PermissionRule(action="deny", tool="delete", pattern=None)

        r4 = parse_rule({"action": "allow", "tool": "execute", "pattern": ""})
        assert r4 == PermissionRule(action="allow", tool="execute", pattern=None)

    @pytest.mark.parametrize(
        "bad",
        [
            "",
            "Maybe(execute)",
            "Allow()",
            "Allow(execute",
            "Allow(execute(foo)",
            "Allow((foo))",
            {"action": "maybe", "tool": "execute"},
            {"action": "allow", "tool": ""},
            {"action": "allow", "tool": "execute", "pattern": 123},
        ],
    )
    def test_invalid_rules_raise_value_error(self, bad: object) -> None:
        with pytest.raises(ValueError):
            parse_rule(bad)  # type: ignore[arg-type]


class TestEvaluateAndPrecedence:
    def test_default_ask_when_no_rules(self) -> None:
        assert evaluate("execute", {"command": "pytest -q"}) == "ask"
        assert evaluate("read_file", {"file_path": "/src/main.py"}) == "ask"

    def test_deny_overrides_allow_regardless_of_order(self) -> None:
        # Even when Allow appears after Deny, Deny MUST win.
        add_rule("Deny(Bash(rm -rf *))")
        add_rule("Allow(execute)")

        assert evaluate("execute", {"command": "rm -rf /tmp/foo"}) == "deny"
        assert evaluate("execute", {"command": "pytest -q"}) == "allow"

        # Also test Allow before Deny.
        add_rule("Allow(edit_file(src/**))")
        add_rule("Deny(edit_file(src/secret.py))")
        assert evaluate("edit_file", {"file_path": "/src/secret.py"}) == "deny"
        assert evaluate("edit_file", {"file_path": "/src/app.py"}) == "allow"

    def test_glob_matching_on_commands_and_paths(self) -> None:
        add_rule("Allow(Bash(pytest *))")
        add_rule("Allow(edit_file(src/**))")
        add_rule("Deny(read_file(.env*))")
        add_rule("Deny(delete)")

        # Command globs (case-sensitive via fnmatchcase)
        assert evaluate("execute", {"command": "pytest -q tests/"}) == "allow"
        assert evaluate("Bash", {"command": "pytest tests/test_a.py"}) == "allow"
        assert evaluate("execute", {"command": "PYTEST -q"}) == "ask"
        assert evaluate("execute", {"command": "git status"}) == "ask"

        # File path globs (leading `/` stripped, `file_path` and `path` supported)
        assert evaluate("edit_file", {"file_path": "/src/pos/perm_rules.py"}) == "allow"
        assert evaluate("edit_file", {"path": "src/main.py"}) == "allow"
        assert evaluate("edit_file", {"file_path": "./src/sub/mod.py"}) == "allow"
        assert evaluate("edit_file", {"file_path": "tests/test_a.py"}) == "ask"

        # Leading `.` in `.env` must be preserved
        assert evaluate("read_file", {"file_path": "/.env"}) == "deny"
        assert evaluate("read_file", {"file_path": ".env.local"}) == "deny"
        assert evaluate("read_file", {"path": "./.env.prod"}) == "deny"
        assert evaluate("read_file", {"file_path": "/README.md"}) == "ask"

        # Tool-wide rule (None pattern) matches all calls
        assert evaluate("delete", {"file_path": "/anything.txt"}) == "deny"
        assert evaluate("delete", {}) == "deny"

    def test_untrusted_project_ignores_allow_but_honors_deny(self, tmp_path: Path) -> None:
        project = tmp_path / "untrusted_repo"
        project.mkdir()
        add_rule("Allow(Bash(pytest *))", scope="project", folder=str(project))
        add_rule("Deny(Bash(curl *))", scope="project", folder=str(project))
        add_rule("Deny(read_file(.env*))", scope="project", folder=str(project))

        # Global allow for curl should still be overridden by untrusted project deny!
        add_rule("Allow(Bash(curl *))", scope="global")

        # Untrusted: project allow ignored, project deny enforced
        untrusted_rules = list_rules(folder=str(project), trusted=False)
        assert PermissionRule("allow", "execute", "pytest *") not in untrusted_rules
        assert PermissionRule("deny", "execute", "curl *") in untrusted_rules
        assert PermissionRule("deny", "read_file", ".env*") in untrusted_rules

        assert evaluate("execute", {"command": "pytest -q"}, folder=str(project), trusted=False) == "ask"
        assert evaluate("execute", {"command": "curl https://example.com"}, folder=str(project), trusted=False) == "deny"
        assert evaluate("read_file", {"file_path": "/.env"}, folder=str(project), trusted=False) == "deny"

        # Trusted: project allow is now loaded and honored; project deny still wins
        trusted_rules = list_rules(folder=str(project), trusted=True)
        assert PermissionRule("allow", "execute", "pytest *") in trusted_rules

        assert evaluate("execute", {"command": "pytest -q"}, folder=str(project), trusted=True) == "allow"
        assert evaluate("execute", {"command": "curl https://example.com"}, folder=str(project), trusted=True) == "deny"


class TestCrudPersistence:
    def test_global_add_list_remove_and_dedup(self, _isolated_global_rules: Path) -> None:
        assert list_rules() == []

        added = add_rule("Allow(Bash(pytest *))")
        assert added == PermissionRule(action="allow", tool="execute", pattern="pytest *", scope="global")
        assert _isolated_global_rules.is_file()

        # Adding an equivalent rule via canonical name does not duplicate
        add_rule("Allow(execute(pytest *))")
        add_rule("Deny(read_file(.env*))")

        rules = list_rules()
        assert len(rules) == 2
        assert rules[0] == PermissionRule("allow", "execute", "pytest *")
        assert rules[1] == PermissionRule("deny", "read_file", ".env*")

        # Atomic write left no stray .tmp files
        stray_tmps = list(_isolated_global_rules.parent.glob("*.tmp"))
        assert stray_tmps == []

        # Remove via alias matches canonical stored rule
        assert remove_rule("Allow(shell(pytest *))") is True
        assert remove_rule("Allow(shell(pytest *))") is False
        assert list_rules() == [PermissionRule("deny", "read_file", ".env*")]

    def test_project_scope_crud_and_validation(self, tmp_path: Path) -> None:
        project = tmp_path / "proj"
        project.mkdir()

        with pytest.raises(ValueError):
            add_rule("Allow(execute)", scope="project", folder=None)

        add_rule("Allow(edit_file(src/**))", scope="project", folder=str(project))
        proj_file = perm_rules.project_permissions_path(project)
        assert proj_file == project / ".pos" / "permissions.json"
        assert proj_file.is_file()

        assert remove_rule("Allow(Edit(src/**))", scope="project", folder=str(project)) is True
        assert list_rules(folder=str(project), trusted=True) == []

    def test_supports_split_and_list_json_formats_and_corrupt_file(
        self, _isolated_global_rules: Path, tmp_path: Path
    ) -> None:
        _isolated_global_rules.parent.mkdir(parents=True, exist_ok=True)
        _isolated_global_rules.write_text(
            json.dumps({
                "allow": ["Bash(pytest *)", {"tool": "Read", "pattern": "docs/**"}],
                "deny": ["Bash(rm -rf *)"],
            }),
            encoding="utf-8",
        )
        assert evaluate("execute", {"command": "pytest -q"}) == "allow"
        assert evaluate("read_file", {"file_path": "/docs/guide.md"}) == "allow"
        assert evaluate("execute", {"command": "rm -rf /"}) == "deny"

        # Bare list format in project file
        project = tmp_path / "list_proj"
        proj_file = project / ".pos" / "permissions.json"
        proj_file.parent.mkdir(parents=True, exist_ok=True)
        proj_file.write_text(json.dumps(["Deny(delete)"]), encoding="utf-8")
        assert evaluate("delete", {"file_path": "/a.txt"}, folder=str(project), trusted=False) == "deny"

        # Corrupt JSON fails safely to empty list
        _isolated_global_rules.write_text("{not valid json", encoding="utf-8")
        assert list_rules() == []

    def test_thread_safe_concurrent_adds(self) -> None:
        errors: list[Exception] = []

        def worker(i: int) -> None:
            try:
                add_rule(f"Allow(Bash(cmd_{i} *))")
                _ = evaluate("execute", {"command": f"cmd_{i} arg"})
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        rules = list_rules()
        assert len(rules) == 16
        for i in range(16):
            assert evaluate("execute", {"command": f"cmd_{i} foo"}) == "allow"


def test_a_windows_path_is_covered_by_rules_written_with_slashes(monkeypatch):
    import ntpath

    monkeypatch.setattr(perm_rules, "os", type("os", (), {"path": ntpath, "sep": "\\"}))
    forms = perm_rules._rule_forms("C:\\Users\\me\\x", "deny")
    assert forms == ["C:/Users/me/x", "/c/Users/me/x", "/Users/me/x"]
    assert "/Users/me/x" not in perm_rules._rule_forms("C:\\Users\\me\\x", "allow")
