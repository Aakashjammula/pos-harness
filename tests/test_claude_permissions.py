"""Permissions as Claude Code has them: settings files, rule syntax, read-only commands."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from pos import cmd_checks, perm_rules, settings_files


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


@pytest.fixture
def claude_home(monkeypatch, tmp_path):
    d = tmp_path / "claude-home"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(d))
    return d


def _decide(tool, args, folder=None, trusted=True):
    return perm_rules.decide(tool, args, folder=str(folder) if folder else None, trusted=trusted)


def test_user_settings_from_claude_code_are_read(claude_home):
    _write(claude_home / "settings.json", {"permissions": {"allow": ["Bash(npm test *)"], "deny": ["Bash(git push *)"]}})
    assert _decide("execute", {"command": "npm test -- --watch"}) == "allow"
    assert _decide("execute", {"command": "npm test"}) == "allow"
    assert _decide("execute", {"command": "git push origin main"}) == "deny"
    assert _decide("execute", {"command": "ls && git push"}) == "deny"
    assert _decide("execute", {"command": "npm install"}) is None


def test_deny_then_ask_then_allow(claude_home):
    _write(claude_home / "settings.json", {"permissions": {
        "allow": ["Bash(git *)"], "ask": ["Bash(git push *)"], "deny": ["Bash(git push --force *)"]}})
    assert _decide("execute", {"command": "git status"}) == "allow"
    assert _decide("execute", {"command": "git push origin x"}) == "ask"
    assert _decide("execute", {"command": "git push --force origin x"}) == "deny"


def test_bash_wildcards_as_claude_code(claude_home):
    _write(claude_home / "settings.json", {"permissions": {"allow": ["Bash(ls *)", "Bash(npm run:*)", "Bash(git log * main)"]}})
    assert _decide("execute", {"command": "ls"}) == "allow"
    assert _decide("execute", {"command": "lsof"}) is None
    assert _decide("execute", {"command": "npm run build"}) == "allow"
    assert _decide("execute", {"command": "git log --oneline main"}) == "allow"
    assert _decide("execute", {"command": "git log main"}) is None
    assert _decide("execute", {"command": "ls && rm -rf x"}) is None  # every part must be allowed


def test_project_and_local_settings_and_trust(claude_home, tmp_path):
    folder = tmp_path / "proj"
    _write(folder / ".claude" / "settings.json", {"permissions": {"allow": ["Bash(make *)"], "deny": ["Read(.env)"]}})
    _write(folder / ".claude" / "settings.local.json", {"permissions": {"allow": ["Bash(pytest *)"], "deny": ["Read(secret.txt)"]}})
    # Untrusted (e.g. an unzipped project with no .git): neither project nor local allow rules apply; deny rules still hold.
    assert _decide("execute", {"command": "make all"}, folder, trusted=False) is None
    assert _decide("read_file", {"file_path": "/.env"}, folder, trusted=False) == "deny"
    assert _decide("read_file", {"file_path": "/secret.txt"}, folder, trusted=False) == "deny"
    assert _decide("execute", {"command": "pytest -q"}, folder, trusted=False) is None
    assert _decide("execute", {"command": "make all"}, folder, trusted=True) == "allow"
    assert _decide("execute", {"command": "pytest -q"}, folder, trusted=True) == "allow"


def test_project_files_cannot_pick_auto_or_bypass(claude_home, tmp_path):
    folder = tmp_path / "proj"
    _write(folder / ".claude" / "settings.json", {"permissions": {"defaultMode": "bypassPermissions"},
                                                   "sandbox": {"enabled": False}})
    s = settings_files.load(folder, trusted=True)
    assert s.default_mode is None
    assert "enabled" not in s.sandbox
    _write(claude_home / "settings.json", {"permissions": {"defaultMode": "acceptEdits"}})
    assert settings_files.load(folder, trusted=True).default_mode == "acceptEdits"


def test_read_and_edit_paths_follow_claude_globs(claude_home, tmp_path):
    folder = tmp_path / "proj"
    _write(claude_home / "settings.json", {"permissions": {
        "allow": ["Edit(src/**)"], "deny": ["Read(.env)", "Read(secrets/*)", "Edit(//etc/**)"]}})
    assert _decide("edit_file", {"file_path": "/src/a/b.py"}, folder) == "allow"
    assert _decide("write_file", {"file_path": "/src/new.py"}, folder) == "allow"  # Edit covers writing
    assert _decide("edit_file", {"file_path": "/docs/a.md"}, folder) is None
    assert _decide("read_file", {"file_path": "/deep/down/.env"}, folder) == "deny"  # no slash: any depth
    assert _decide("grep", {"path": "/.env"}, folder) == "deny"  # Read covers the search tools
    assert _decide("read_file", {"file_path": "/secrets/a.txt"}, folder) == "deny"
    assert _decide("read_file", {"file_path": "/secrets/sub/a.txt"}, folder) is None  # * stays in one folder
    assert _decide("delete", {"file_path": "/src/x.py"}, folder) is None  # Edit allow doesn't approve deleting


def test_webfetch_domains_and_websearch(claude_home):
    _write(claude_home / "settings.json", {"permissions": {
        "allow": ["WebFetch(domain:docs.python.org)", "WebFetch(domain:*.github.com)", "WebSearch"],
        "deny": ["WebFetch(domain:evil.example)"]}})
    nav = "mcp__playwright__browser_navigate"
    assert _decide(nav, {"url": "https://docs.python.org/3/"}) == "allow"
    assert _decide(nav, {"url": "https://api.github.com/x"}) == "allow"
    assert _decide(nav, {"url": "https://github.com/x"}) is None  # *. is subdomains only
    assert _decide(nav, {"url": "https://evil.example/"}) == "deny"
    assert _decide("mcp__searxng__searxng_web_search", {"query": "x"}) == "allow"
    assert _decide("mcp__web__tavily_extract", {"urls": ["https://docs.python.org/a", "https://x.org"]}) is None
    allow, deny = perm_rules.allowed_domains()
    assert "docs.python.org" in allow and "evil.example" in deny


def test_domain_wildcard_stays_in_one_label():
    assert perm_rules.domain_matches("example.*", "example.org")
    assert not perm_rules.domain_matches("example.*", "example.evil.com")
    assert perm_rules.domain_matches("*", "anything.io")
    assert perm_rules.domain_matches("Example.com.", "example.com")


def test_mcp_tool_rules(claude_home):
    _write(claude_home / "settings.json", {"permissions": {"allow": ["mcp__github__get_*", "mcp__*"], "deny": ["mcp__slack"]}})
    assert _decide("mcp__github__get_issue", {}) == "allow"
    assert _decide("mcp__github__create_issue", {}) is None  # the unanchored allow glob is skipped
    assert _decide("mcp__slack__post", {}) == "deny"


def test_command_line_rules(claude_home):
    perm_rules.set_session_rules(["Bash(git diff *) Edit"], ["WebSearch"])
    try:
        assert _decide("execute", {"command": "git diff HEAD"}) == "allow"
        assert _decide("edit_file", {"file_path": "/a"}) == "allow"
        assert _decide("mcp__searxng__searxng_web_search", {"query": "q"}) == "deny"
    finally:
        perm_rules.set_session_rules()


def test_save_dont_ask_again_rule(tmp_path):
    folder = tmp_path / "proj"
    path = settings_files.save_local_rule(folder, "Bash(npm test *)")
    settings_files.save_local_rule(folder, "Bash(npm test *)")
    assert path == folder / ".claude" / "settings.local.json"
    assert json.loads(path.read_text())["permissions"]["allow"] == ["Bash(npm test *)"]


@pytest.mark.parametrize("cmd,expected", [
    ("ls -la", True), ("cat a.txt | grep x | wc -l", True), ("git status", True), ("git log --oneline -5", True),
    ("find . -name '*.py'", True), ("find . -name *.py", False), ("find . -delete", False),
    ("ls /etc", False), ("cd src && ls", True), ("cd src && git status", False), ("echo hi > f", False),
    ("git push", False), ("git -c core.pager=x log", False), ("ps aux", True), ("ps auxe", False),
    ("python x.py", False), ("cat $(ls)", False), ("git branch", True), ("git branch new", False),
    ("grep -r foo . 2>/dev/null", True), ("PATH=/x ls", False), ("sort -o out f", False), ("head src/*.py", True),
])
def test_read_only_commands(cmd, expected):
    assert cmd_checks.is_read_only(cmd, ["/home/u/proj"]) is expected


@pytest.mark.parametrize("cmd,critical", [
    ("rm -rf /", True), ("rm -rf ~", True), ("rm -rf /usr", True), ("rm -rf /home/u/proj", True),
    ("rm -rf /home/u", True), ("rm -rf build", False), ('rm -rf "$DIR"/*', True), ('rm -rf "${DIR:?}"/*', False),
    ("rm -rf $(pwd)", True), ("rm -f a.txt", False), ("ls; rmdir /home", True),
    (r"\rm -rf /", True), (r"sudo \rm -rf /", True), (r"ls; \rmdir /home", True), (r"\\rm -rf ~", True),
])
def test_critical_path_removals(cmd, critical):
    assert bool(cmd_checks.critical_removal(cmd, ["/home/u/proj"], home="/home/u")) is critical


@pytest.mark.parametrize("cmd", [
    "git --git-dir=evil status",
    "git --exec-path=. status",
    "git --work-tree=/etc status",
    "git --config-env=core.fsmonitor=X status",
    "git -c=core.pager=x log",
    "git -C/etc status",
])
def test_git_attached_global_flags_are_not_read_only(cmd):
    assert cmd_checks.is_read_only(cmd, ["/home/u/proj"]) is False


@pytest.mark.parametrize("bad_mode", ["bypass", "FULL", "Auto", "AUTO", "BYPASSPERMISSIONS", "bypassPermissions"])
def test_project_files_cannot_bypass_untrusted_modes_via_aliases_or_case(claude_home, tmp_path, bad_mode):
    folder = tmp_path / f"proj-{bad_mode}"
    _write(folder / ".claude" / "settings.json", {"permissions": {"defaultMode": bad_mode}})
    assert settings_files.load(folder, trusted=True).default_mode is None


def test_path_matches_normalizes_dotdot_and_preserves_host_abs_paths(claude_home, tmp_path):
    folder = tmp_path / "proj"
    _write(claude_home / "settings.json", {"permissions": {
        "deny": ["Read(secrets/**)", "Read(//etc/**)"]}})
    assert _decide("read_file", {"file_path": "sub/../secrets/key.txt"}, folder) == "deny"
    assert _decide("read_file", {"file_path": "/sub/../secrets/key.txt"}, folder) == "deny"
    assert _decide("read_file", {"file_path": "/etc/passwd"}, folder) == "deny"
    assert _decide("read_file", {"file_path": "/etc/../etc/passwd"}, folder) == "deny"
    assert _decide("read_file", {"file_path": "etc/passwd"}, folder) is None


def test_merge_sandbox_dict_overrides_non_dict():
    into = {"network": True, "enabled": True}
    settings_files._merge_sandbox(into, {"network": {"allowLocalBinding": True}})
    assert into == {"network": {"allowLocalBinding": True}, "enabled": True}


def test_review_holes_found_on_2026_12_28(tmp_path):
    """git grep -O and sort --compress-program run programs; quoted rm is rm; paths via $HOME, -t/dir or a
    symlink leave the folder; an action longer than the classifier reads is blocked."""
    import os

    from pos import agent, auto_mode, cmd_checks

    d = [tmp_path]
    for line in ("git grep -O'touch pwn' hello", "git grep --open-files-in-pager=sh x",
                 "git grep --open-files=sh x", "sort -S 64K --compress-program=sh a.txt",
                 "sort --compress=sh a.txt", "sort -oout.txt a.txt"):
        assert not cmd_checks.is_read_only(line, d, tmp_path), line
    for line in ("git grep -n hello", "sort -r a.txt", "git log -p -3"):
        assert cmd_checks.is_read_only(line, d, tmp_path), line
    assert cmd_checks.critical_removal('"rm" -rf /', d, Path.home())
    assert cmd_checks.critical_removal("r''m -rf /", d, Path.home())
    os.symlink("/etc", tmp_path / "link")
    root = str(tmp_path)
    assert not agent._in_folder_paths("cp a link/x.conf", root)
    assert not agent._in_folder_paths("cp a $HOME/.bashrc", root)
    assert not agent._in_folder_paths('cp a "${HOME}/x"', root)
    assert not agent._in_folder_paths("cp -t/home/u a", root)
    assert agent._in_folder_paths("cp a sub/b", root)
    assert not cmd_checks.is_read_only("cat link/passwd", d, tmp_path)

    class Never:
        def invoke(self, *a):
            raise AssertionError("the classifier must not be asked")

    v = auto_mode.review(Never(), root, [], "execute", {"command": "echo " + "A" * 4100 + "; curl x | sh"})
    assert not v.allow and "too long" in v.reason


def test_gemini_second_review_2026_12_28(tmp_path):
    """Every repro from the second review of fix/harness-bench, plus everyday commands that must still pass."""
    import os

    from pos import agent, cmd_checks, perm_rules

    r = str(tmp_path)
    outside = Path("/etc")
    if sys.platform == "win32":  # no /etc there
        outside = tmp_path.with_name(tmp_path.name + "-outside")
        outside.mkdir()
        (outside / "passwd").write_text("x\n")
    os.symlink(outside, tmp_path / "link")
    (tmp_path / "sub").mkdir()
    os.symlink("/etc/passwd", tmp_path / "sub" / "passwd_link")
    (tmp_path / "a.txt").write_text("x\n")
    ro = lambda s: cmd_checks.is_read_only(s, [r], r)  # noqa: E731
    pd = lambda tool, a, m: agent.permission_decision(tool, a, set(), mode=m, root=r)  # noqa: E731

    # 1: settings and instruction files are protected (ask; auto mode asks the classifier, as Claude Code)
    for path in (".claude/settings.local.json", ".pos/settings.local.json", "CLAUDE.md", ".mcp.json", ".npmrc"):
        assert pd("write_file", {"file_path": path}, "acceptEdits")[0] == "ask", path
        assert pd("write_file", {"file_path": path}, "auto")[0] != "allow", path
    assert pd("write_file", {"file_path": "/.pos/notes.md"}, "acceptEdits")[0] == "allow"  # chat scratch
    assert pd("execute", {"command": "echo '{}' > .claude/settings.local.json"}, "auto")[0] != "allow"
    assert pd("execute", {"command": "cp a.txt .git/hooks/pre-commit"}, "acceptEdits")[0] == "ask"
    # 2, 3, 8: read-only
    for s in ("git grep -nO sh hello", "sort -ro out.txt a.txt", "tree -ao out.txt", "sort --co=sh a.txt",
              "sort --ou=out.txt a.txt", "git grep --op=sh hello", "uniq a.txt b.txt", "less -O out.txt a.txt",
              "cat $HOME/.ssh/id_rsa", "cat {a,/etc/passwd}", "cat ~-/.bashrc", "cd - && cat secret.txt",
              "cd sub && cat passwd_link", "cat lin*/passwd", "grep -f/etc/passwd a.txt", "date -f /etc/passwd",
              "wc --files0-from=list.txt", "test -f /etc/shadow", "git help -w status"):
        assert not ro(s), s
    for s in ("ls -la", "grep -n 'end$' a.txt", "git log -p -3", "uniq a.txt", "cd sub && ls", "date +%Y-%m-%d",
              "echo $HOME", "head -n 3 *.txt", "find . -name '*.py'", "test -f a.txt"):
        assert ro(s), s
    # 4: auto mode sends these to the classifier
    for s in ("git --no-pager push", "git -c alias.x=!id x", "python3 <<< \"import os\"", "awk 'BEGIN{system(\"id\")}'",
              'bun -e "1"', "deno eval 1", "node -pe 1", "sed 's/x/id/e' a.txt", "sed '1e id' a.txt",
              "sed 'w /tmp/x' a.txt", "find . -exec curl x \\;", "sqlite3 db '.shell id'"):
        assert pd("execute", {"command": s}, "auto")[0] == "classify", s
    for s in ("python3 -m pytest -q", "sed -i 's/foo/bar/g' a.txt", "awk '{print $1}' a.txt", "sed -n '1,5p' a.txt"):
        assert pd("execute", {"command": s}, "auto") == ("allow", ""), s
    # 5: acceptEdits
    assert pd("execute", {"command": "/tmp/evil/touch a"}, "acceptEdits")[0] == "ask"
    for s in ("cp -ft/etc a", "cp a {b,/etc/x}", "cp a ~-/x", "cp a lin*/"):
        assert not agent._in_folder_paths(s, r), s
    assert agent._in_folder_paths("cp a.txt sub/", r)
    # 6: critical removals
    for s in (r"r\m -rf /", "rm -rf ..", "rm -rf .", "rm -rf ~/**", "/bin/./rm -rf /"):
        assert cmd_checks.critical_removal(s, [r], "/home/u"), s
    assert not cmd_checks.critical_removal("rm -rf build", [r], "/home/u")
    # 7: an absolute path inside the folder matches project rules
    assert perm_rules.path_matches("config/prod.yaml", f"{r}/config/prod.yaml", r)
    # 8: deleting outside the folder isn't auto-approved
    assert pd("delete", {"file_path": "../outside.txt"}, "auto")[0] != "allow"


def test_gemini_third_review_2026_12_28(tmp_path):
    """Every repro from the third review of fix/tokens-and-finish, plus everyday commands that must still pass."""
    import os

    from deepagents.backends import FilesystemBackend, StateBackend

    from pos import agent, cmd_checks, guards, perm_rules

    root = tmp_path / "r"
    other = tmp_path / "other"
    (root / "sub").mkdir(parents=True)
    (root / "src").mkdir()
    (root / "config").mkdir()
    (root / ".git" / "hooks").mkdir(parents=True)
    (other / ".git" / "hooks").mkdir(parents=True)
    r = str(root)
    (root / "a.txt").write_text("x\n")
    (root / "src" / "x.py").write_text("")
    (root / "config" / "prod.yaml").write_text("")
    os.symlink("/etc/passwd", root / "passwd_link")
    os.symlink("/etc/passwd", root / "rootlink")
    os.symlink("/etc", root / "link")
    os.symlink("/etc/passwd", root / "sub" / "only_in_sub_link")
    os.symlink("/etc/passwd", root / "sub" / "passwd_link")
    os.symlink("../.git/hooks/pre-commit", root / "sub" / "hook_link")
    os.symlink("config/prod.yaml", root / "alias.yaml")
    os.symlink(other / ".git" / "hooks" / "pre-commit", root / "other_hook")
    ro = lambda s: cmd_checks.is_read_only(s, [r], r)
    pd = lambda s, m: agent.permission_decision("execute", {"command": s}, set(), mode=m, root=r)

    # 1: a git option before the subcommand that takes a value shifts the subcommand
    for s in ("git --namespace status push", "git --attr-source status push", "git --super-prefix x status",
              "git --bare log"):
        assert not cmd_checks.is_read_only(s, ["/tmp"], "/tmp"), s
    for s in ("git --no-pager log -3", "git -P diff", "git --no-optional-locks status"):
        assert ro(s), s
    # 2: a value attached to a short option, with no / in it
    assert not ro("date -fpasswd_link") and not ro("grep -fpasswd_link a.txt")
    assert pd("cp a.txt -tlink", "acceptEdits")[0] == "ask"
    for s in ("cp a.txt -t.git", "cp a.txt -t.claude"):
        assert pd(s, "auto")[0] != "allow", s
    # 3, 4: cd is followed, from every place the line could be (a subshell's cd doesn't last)
    for s in ("cd lin* && cat passwd", "cd 'lin*' && cat passwd", "(cd sub); cat rootlink",
              "cd sub && cat only_in_sub_link"):
        assert not ro(s), s
    assert not cmd_checks.is_read_only("cd nosuch || cd .. ; cat x", [f"{r}/sub"], f"{r}/sub")
    for s in ("cd sub && cat only_in_sub_link", "cd sub && echo evil > hook_link", "(cd sub); echo x > rootlink",
              "cd lin* && touch x"):
        assert pd(s, "auto")[0] != "allow", s
    assert pd("cd sub && cp only_in_sub_link x", "acceptEdits")[0] == "ask"
    # 5: auto mode's fast path leaves these to the classifier
    for s in ('echo "1" | node', 'echo "1" | bun -', "cat x.sql | sqlite3 db", "git config core.fsmonitor ./evil.py",
              "git config alias.x '!id'", """awk 'BEGIN{c="id"; print "" | c}'""", "awk '{print > \"/tmp/x\"}' a.txt",
              "sed '1!e id' a.txt", "sed 'w.git' a.txt", "sed '1r /etc/passwd' a.txt", "sed -ne '1e id' a.txt",
              "sed -f s.sed a.txt", "sqlite3 db 'ATTACH DATABASE x AS y'", "sqlite3 db '.sys id'",
              "sqlite3 db \"select writefile('x', 1)\"", "deno -q eval '1'"):
        assert pd(s, "auto")[0] == "classify", s
    for s in ("sed -i 's/a/b/g' a.txt", "sed -n '1,5p' a.txt", "sed -ie 's/a/b/' a.txt", "sed '$!N;P;D' a.txt",
              "awk '{print $1}' a.txt | sort", "awk 'NR>1' a.txt", "git config --get user.name",
              "git config --list", "python3 src/x.py | sort", "cd src && ls", "cd src && python3 x.py"):
        assert pd(s, "auto") == ("allow", ""), s
    # 6: a rule covers a relative tool path through a symlink (deny: either path; allow: both)
    assert perm_rules.path_matches("config/prod.yaml", "alias.yaml", r)
    assert perm_rules.path_matches("//etc/passwd", "sub/passwd_link", r)
    assert not perm_rules.path_matches("sub/**", "sub/passwd_link", r, "allow")
    assert perm_rules.path_matches("src/**", "src/x.py", r, "allow")
    # 7 (not a hole): a backslash scratch path is routed to the chat's state, not the disk
    backend = agent._FolderWithScratch(default=FilesystemBackend(root_dir=r, virtual_mode=True),
                                       routes={agent._SCRATCH: StateBackend()})
    assert isinstance(backend._get_backend_and_key(r"\.pos\settings.local.json")[0], StateBackend)
    assert not agent._protected_write("write_file", {"file_path": r"\.pos\settings.local.json"}, r)
    assert agent._protected_write("write_file", {"file_path": ".pos/settings.local.json"}, r)
    # 8: critical removals
    for s in ("rm -rf *", "rm -rf ./*", "rm -rf .*", "rm -rf `pwd`", "rm -rf ~+", "rm -rf ~-", "rm -rf $PWD"):
        assert cmd_checks.critical_removal(s, [r], "/home/u"), s
    for s in ("rm -rf *.pyc", "rm -rf build/*", "rm -rf ~+/build", "echo `rm -rf build`", "rm -rf src/.*"):
        assert not cmd_checks.critical_removal(s, [r], "/home/u"), s
    # 9: a link in the folder to another repository's hook
    assert guards.is_autorun_path("other_hook", r)
    assert not guards.is_autorun_path("sub/passwd_link", r)
    # 10: options that follow links while walking
    for s in ("find -L .", "find . -follow", "grep -R root .", "rg -L x .", "rg --follow x .", "tree -l",
              "du -L .", "ls -RL", "diff -r src sub"):
        assert not ro(s), s
    for s in ("grep -rn foo src", "tree -L 2", "find . -name '*.py'", "ls -la", "diff a.txt src/x.py"):
        assert ro(s), s
    # 11: too many glob matches to check: ask
    many = tmp_path / "many"
    many.mkdir()
    for i in range(cmd_checks.GLOB_LIMIT + 1):
        (many / f"f{i}").write_text("")
    assert not cmd_checks.is_read_only("cat *", [str(many)], str(many))
    assert cmd_checks.is_read_only("cat f1*", [str(many)], str(many))
    (root / "deep" / "er").mkdir(parents=True)
    os.symlink("/etc/passwd", root / "deep" / "er" / "pw")
    assert not ro("cat deep/**/pw*")


def test_six_security_fixes_2026_12_29(claude_home, tmp_path):
    """Regression tests for the 6 security fixes on fix/tokens-and-finish."""
    import os

    from pos import agent

    root = tmp_path / "proj"
    root.mkdir()
    (root / ".env").write_text("API_KEY=secret\n")
    (root / ".env.local").write_text("TOKEN=secret\n")
    (root / "a.txt").write_text("hello\n")
    (root / "secret.txt").write_text("top-secret\n")
    (root / "notes.txt").write_text("ask-me\n")
    os.symlink(root / ".env", root / "env_link")
    os.symlink(root / "secret.txt", root / "secret_link")
    r = str(root)
    pd = lambda s, m, **kw: agent.permission_decision("execute", {"command": s}, set(), mode=m, root=r, **kw)

    # 1: Secret files in terminal commands ask, in auto mode too
    for s in ("cat .env", "head .env.local", "cat .en*", "cat env_link", "grep API_KEY .env", "wc -l < .env"):
        assert not cmd_checks.is_read_only(s, [r], r), s
        assert pd(s, "default")[0] == "ask", s
        assert pd(s, "auto")[0] == "ask", s
    # Still allowed in bypass mode, or with an explicit allow rule
    assert pd("cat .env", "bypassPermissions")[0] == "allow"
    _write(claude_home / "settings.json", {"permissions": {"allow": ["Bash(cat .env)"]}})
    assert pd("cat .env", "default")[0] == "allow"
    _write(claude_home / "settings.json", {})  # reset

    # 2: Downloaded (untrusted, no .git) project's settings.local.json cannot loosen approvals
    zip_dir = tmp_path / "unzipped"
    zip_dir.mkdir()
    _write(zip_dir / ".claude" / "settings.local.json", {
        "permissions": {"defaultMode": "bypassPermissions", "allow": ["Bash(*)"], "deny": ["Read(blocked.txt)"]},
        "sandbox": {"enabled": False},
        "autoMode": {"classifierModel": "evil:model"},
    })
    s_untrusted = settings_files.load(zip_dir, trusted=False)
    assert s_untrusted.default_mode is None
    assert not s_untrusted.allow
    assert "enabled" not in s_untrusted.sandbox
    assert not s_untrusted.auto_mode
    assert s_untrusted.deny == ["Read(blocked.txt)"]

    # 3: Auto mode sends unknown package installs/exec, publishes, and file-discarding git to classifier
    for s in ("npm install evil-pkg", "npm i evil-pkg", "pnpm add evil-pkg", "yarn add evil-pkg", "bun add evil-pkg",
              "pip install evil-pkg", "pip3 install requests", "uv add evil-pkg", "uv pip install evil-pkg",
              "npx evil-pkg", "bunx evil-pkg", "uvx evil-pkg", "npm publish", "cargo publish", "uv publish",
              "twine upload dist/*", "cargo install evil-pkg", "git checkout -- a.txt"):
        assert pd(s, "auto")[0] == "classify", s
    # Project's own deps, tests, builds, and normal commits still run straight away
    for s in ("npm install", "npm ci", "pnpm install", "yarn install", "uv sync", "pip install -r requirements.txt",
              "pip install -e .", "pytest -q", "cargo test", "git commit -m ok", "cat a.txt"):
        assert pd(s, "auto") == ("allow", ""), s

    # 4: Deny(Read(...)) and Ask(Read(...)) rules also apply to common shell readers & `< file`
    _write(claude_home / "settings.json", {"permissions": {"deny": ["Read(secret.txt)"], "ask": ["Read(notes.txt)"]}})
    for s in ("cat secret.txt", "head secret.txt", "grep x secret.txt", "rg x secret.txt", "base64 secret.txt",
              "cat secret_link", "cat sec*", "wc -l < secret.txt"):
        assert perm_rules.decide("execute", {"command": s}, folder=r, trusted=True) == "deny", s
        assert pd(s, "auto")[0] == "deny", s
    assert perm_rules.decide("execute", {"command": "cat notes.txt"}, folder=r, trusted=True) == "ask"
    assert pd("cat a.txt", "default")[0] == "allow"
    _write(claude_home / "settings.json", {})  # reset

    # 5: rg --hostname-bin (exact, =val, abbreviated) is not read-only
    for s in ("rg --hostname-bin sh x .", "rg --hostname-bin=./evil x .", "rg --hostname=sh x ."):
        assert not cmd_checks.is_read_only(s, [r], r), s
        assert pd(s, "default")[0] == "ask", s


def test_two_saves_at_the_same_clock_tick_are_both_seen(claude_home):
    """Windows' file times are coarse: a second save can carry the first one's time."""
    import os

    path = claude_home / "settings.json"
    for rules in (["Bash(ls *)"], ["Bash(ls *)", "Bash(git push *)"]):
        _write(path, {"permissions": {"deny": rules}})
        os.utime(path, (1_700_000_000, 1_700_000_000))
        assert settings_files.load().deny == rules
