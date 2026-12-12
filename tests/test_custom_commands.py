"""Unit tests for file-based custom slash commands and built-in `/review`."""

from __future__ import annotations

from pathlib import Path

from pos import custom_commands
from pos.custom_commands import (
    BUILTIN_COMMANDS,
    MAX_COMMAND_BYTES,
    expand_command,
    list_commands,
    parse_frontmatter,
)


def _isolate_global(monkeypatch, tmp_path: Path) -> Path:
    global_dir = tmp_path / "global-commands"
    global_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("POS_COMMANDS_DIR", str(global_dir))
    return global_dir


def test_builtin_review_discovery_and_expansion(monkeypatch, tmp_path):
    _isolate_global(monkeypatch, tmp_path)

    assert "review" in BUILTIN_COMMANDS

    cmds = list_commands()
    assert len(cmds) == 1
    review = cmds[0]
    assert set(review.keys()) == {"name", "description", "argument_hint", "source", "builtin"}
    assert review["name"] == "review"
    assert review["builtin"] is True
    assert review["source"] == "builtin"
    assert review["description"]

    expanded_default = expand_command("review")
    assert expanded_default is not None
    assert "git status" in expanded_default
    assert "git diff" in expanded_default
    assert "$ARGUMENTS" not in expanded_default

    expanded_with_arg = expand_command("/review", "HEAD~2..HEAD focus on auth")
    assert expanded_with_arg is not None
    assert "HEAD~2..HEAD focus on auth" in expanded_with_arg
    assert "git diff" in expanded_with_arg


def test_precedence_global_pos_and_claude_override(monkeypatch, tmp_path):
    global_dir = _isolate_global(monkeypatch, tmp_path)
    proj = tmp_path / "project"
    pos_dir = proj / ".pos" / "commands"
    claude_dir = proj / ".claude" / "commands"
    pos_dir.mkdir(parents=True)
    claude_dir.mkdir(parents=True)

    # Global defines alpha, shared, and overrides review
    (global_dir / "alpha.md").write_text(
        "---\ndescription: Global alpha\n---\nGlobal alpha body",
        encoding="utf-8",
    )
    (global_dir / "shared.md").write_text("From global", encoding="utf-8")

    # Project .pos overrides shared and review, adds beta
    (pos_dir / "shared.md").write_text("From pos", encoding="utf-8")
    (pos_dir / "review.md").write_text(
        "---\ndescription: Custom project review\n---\nCustom review: $ARGUMENTS",
        encoding="utf-8",
    )
    (pos_dir / "beta.md").write_text("From pos beta", encoding="utf-8")

    # Project .claude overrides shared and adds gamma
    (claude_dir / "shared.md").write_text("From claude", encoding="utf-8")
    (claude_dir / "gamma.md").write_text("From claude gamma", encoding="utf-8")

    # Without folder, only builtin + global are visible
    no_folder = {c["name"]: c for c in list_commands()}
    assert list(no_folder.keys()) == ["alpha", "review", "shared"]
    assert no_folder["review"]["builtin"] is True
    assert expand_command("shared") == "From global"

    # With folder, later sources override earlier ones and list is sorted
    with_folder_list = list_commands(folder=str(proj))
    names = [c["name"] for c in with_folder_list]
    assert names == sorted(names)
    assert names == ["alpha", "beta", "gamma", "review", "shared"]

    by_name = {c["name"]: c for c in with_folder_list}
    assert by_name["review"]["builtin"] is False
    assert by_name["review"]["description"] == "Custom project review"
    assert ".pos/commands/review.md" in by_name["review"]["source"].replace("\\", "/")
    assert expand_command("review", "src/", folder=str(proj)) == "Custom review: src/"

    # .claude/commands overrides .pos/commands which overrides global
    assert ".claude/commands/shared.md" in by_name["shared"]["source"].replace("\\", "/")
    assert expand_command("shared", folder=str(proj)) == "From claude"


def test_frontmatter_parsing_and_fallback(monkeypatch, tmp_path):
    global_dir = _isolate_global(monkeypatch, tmp_path)

    (global_dir / "deploy.md").write_text(
        "---\r\n"
        "# comment line\r\n"
        "description: 'Deploy a service'\r\n"
        'argument-hint: "<env> <version>"\r\n'
        "---\r\n"
        "\r\n"
        "Deploy $1 at version $2.",
        encoding="utf-8",
    )
    (global_dir / "plain.md").write_text(
        "# Summarize changes\n\nLook at recent commits.",
        encoding="utf-8",
    )
    (global_dir / "unclosed.md").write_text(
        "---\ndescription: Not closed\nStill body text",
        encoding="utf-8",
    )

    by_name = {c["name"]: c for c in list_commands()}
    assert by_name["deploy"]["description"] == "Deploy a service"
    assert by_name["deploy"]["argument_hint"] == "<env> <version>"
    assert by_name["plain"]["description"] == "Summarize changes"
    assert by_name["plain"]["argument_hint"] == ""

    meta, body = parse_frontmatter("---\ndescription: Not closed\nStill body text")
    assert meta == {}
    assert "Still body text" in body


def test_argument_substitution_and_append(monkeypatch, tmp_path):
    global_dir = _isolate_global(monkeypatch, tmp_path)

    (global_dir / "posargs.md").write_text(
        "First=$1 Second=$2 Third=$3 All=$ARGUMENTS",
        encoding="utf-8",
    )
    (global_dir / "positional_only.md").write_text(
        "Compare $1 with $2",
        encoding="utf-8",
    )
    (global_dir / "no_placeholder.md").write_text(
        "Check all TODOs in the repo.",
        encoding="utf-8",
    )

    # Quoted args via shlex.split
    out = expand_command("posargs", '"hello world" second_arg')
    assert out == 'First=hello world Second=second_arg Third= All="hello world" second_arg'

    # Unbalanced quotes fall back to .split()
    out_unbalanced = expand_command("positional_only", '"unclosed quote')
    assert out_unbalanced == 'Compare "unclosed with quote'

    # Single-pass substitution prevents re-expanding values containing $2 or $ARGUMENTS
    out_no_reexpand = expand_command("positional_only", "$2 safe")
    assert out_no_reexpand == "Compare $2 with safe"

    # Template without $ARGUMENTS appends \n\n{arguments} when non-empty
    assert expand_command("no_placeholder", "src/pos") == "Check all TODOs in the repo.\n\nsrc/pos"
    assert expand_command("no_placeholder", "") == "Check all TODOs in the repo."
    assert expand_command("no_placeholder", "   ") == "Check all TODOs in the repo."

    # Unknown and invalid names return None
    assert expand_command("does-not-exist") is None
    assert expand_command("../etc/passwd") is None


def test_invalid_command_filenames_ignored(monkeypatch, tmp_path):
    global_dir = _isolate_global(monkeypatch, tmp_path)

    (global_dir / "Valid_Cmd-1.md").write_text("ok", encoding="utf-8")
    (global_dir / "_leading_underscore.md").write_text("bad", encoding="utf-8")
    (global_dir / "-leading-dash.md").write_text("bad", encoding="utf-8")
    (global_dir / "has space.md").write_text("bad", encoding="utf-8")
    (global_dir / ("a" * 42 + ".md")).write_text("too long", encoding="utf-8")
    (global_dir / "not_markdown.txt").write_text("ignore", encoding="utf-8")
    (global_dir / "dir_named.md").mkdir()

    names = [c["name"] for c in list_commands()]
    assert names == ["review", "valid_cmd-1"]


def test_symlink_escape_rejected(monkeypatch, tmp_path):
    global_dir = _isolate_global(monkeypatch, tmp_path)

    secret = tmp_path / "outside_secret.md"
    secret.write_text("TOP SECRET", encoding="utf-8")

    # Escaping symlink must be rejected
    escape_link = global_dir / "leak.md"
    escape_link.symlink_to(secret)

    # Internal symlink inside commands dir is allowed
    real_cmd = global_dir / "real.md"
    real_cmd.write_text("Real command body", encoding="utf-8")
    internal_link = global_dir / "alias.md"
    internal_link.symlink_to(real_cmd)

    names = [c["name"] for c in list_commands()]
    assert "leak" not in names
    assert "real" in names
    assert "alias" in names
    assert expand_command("leak") is None
    assert expand_command("alias") == "Real command body"


def test_size_cap_rejects_files_over_64kb(monkeypatch, tmp_path):
    global_dir = _isolate_global(monkeypatch, tmp_path)

    exact_file = global_dir / "exact.md"
    exact_file.write_bytes(b"a" * MAX_COMMAND_BYTES)

    oversized_file = global_dir / "huge.md"
    oversized_file.write_bytes(b"b" * (MAX_COMMAND_BYTES + 1))

    names = [c["name"] for c in list_commands()]
    assert "exact" in names
    assert "huge" not in names
    assert expand_command("exact") == "a" * MAX_COMMAND_BYTES
    assert expand_command("huge") is None
    assert custom_commands.MAX_COMMAND_BYTES == 64 * 1024
