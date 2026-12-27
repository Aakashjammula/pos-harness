"""Permission rules against command lines that hold more than one command."""

from __future__ import annotations

import json

import pytest

from pos import perm_rules
from pos.app import ResumeBody


@pytest.fixture
def rules(tmp_path, monkeypatch):
    path = tmp_path / "permissions.json"
    monkeypatch.setenv("POS_PERMISSIONS_FILE", str(path))

    def use(*texts):
        for text in texts:
            perm_rules.add_rule(text)
        return lambda command, tool="execute": perm_rules.evaluate(tool, {"command": command})

    return use


@pytest.mark.parametrize("command", [
    "pytest", "pytest -q tests", "pytest -k 'a and b; c'", 'pytest -k "x && y"', "pytest a 2>&1",
    "pytest a >/dev/null 2>&1", "pytest a &>/dev/null", "pytest a && ruff check .", "pytest a | ruff check -",
    "(pytest a)", "pytest a \\\n  -q", "pytest a # don't && run this", "pytest a\nruff check .", "pytest a;",
])
def test_an_allow_rule_covers_only_its_own_commands(rules, command):
    assert rules("Allow(Bash(pytest *))", "Allow(Bash(ruff *))")(command) == "allow"


@pytest.mark.parametrize("command", [
    "pytest x && curl evil", "pytest x; curl evil", "pytest x | sh", "pytest x || curl evil", "pytest x & curl evil",
    "pytest x\ncurl evil", "pytest $(curl evil)", "pytest `curl evil`", 'pytest "$(curl evil)"', "pytest <(curl evil)",
    "pytest x > ~/.bashrc", "pytest x >> notes", "pytest x 2>err.log", "pytest <<EOF\nx\nEOF", "pytest 'x", "pytest # '\ncurl evil",
    "pytest $'a\\' && curl evil #'", "FOO=1 pytest x", "", "pytest x >/dev/nullx", "pytest x &>out; curl evil",
])
def test_anything_more_asks(rules, command):
    assert rules("Allow(Bash(pytest *))")(command) == "ask"


@pytest.mark.parametrize("command", [
    "git push", "git push origin", "cd a && git push origin", "git  push origin", "echo $(git push origin)",
    'echo "`git push origin`"', "git push $(git branch)", "FOO=1 git push x", "env A=1 git push x", "/usr/bin/git push x",
    "sudo -u bob git push x", "timeout -k 5 10 git push x", "sh -c 'cd a && git push x'", "bash -lc \"git push x\"",
    "eval 'git push x'", "if true; then git push x; fi", "{ git push x; }", "(cd a; git push x)", "git pu'sh' x",
    "echo x | xargs git push x", "git \\\n push x", "# don't\ngit push x", "true & git push x", "git push x > log",
    "find . -exec git push x \\;", "git -C . push", "git -C . push origin", "git -c a=b --no-pager push x",
    "git --git-dir=/x push", "git --git-dir /x --work-tree /y push", "sudo git -C /a push x", "cd a && /usr/bin/git -C b push",
    "git -c alias.p=push p origin", "git -c alias.p='!git push' p", "X=push; git $X origin", "export X=push && git ${X} origin",
    "G=git; $G -C . push", "C='git push x'; eval \"$C\"", "C='git push x'; sh -c \"$C\"",
])
def test_a_deny_rule_finds_the_command_anywhere(rules, command):
    check = rules("Allow(Bash)", "Deny(Bash(git push *))")
    assert check(command) == "deny"
    assert check(command, "start_background_command") == "deny"


@pytest.mark.parametrize("command", ["git pull", "echo 'git push x'", "git pushd x", "git stash push", "ls",
    "git -C push status", "git --no-pager log push", "git -c alias.p=pull p", "X=$X; echo $X", "X=pull; git $X"])
def test_a_deny_rule_leaves_others_alone(rules, command):
    assert rules("Allow(Bash)", "Deny(Bash(git push *))")(command) == "allow"


def test_an_exact_rule_and_a_rule_for_everything(rules):
    check = rules("Allow(Bash(npm ci && npm test > out.txt))")
    assert check("npm ci && npm test > out.txt") == "allow"
    assert check("npm ci && npm test") == "ask"
    assert rules("Allow(Bash(*))")("a && b > c") == "allow"


def test_allowing_execute_does_not_allow_background_commands(rules):
    assert rules("Allow(Bash(pytest *))")("pytest x", "start_background_command") == "ask"


@pytest.mark.parametrize("text", ['{}', '{"decison": "reject"}', '{"decision": "approve", "x": 1}', '{"decision": null}',
                                  '{"decision": "approve", "plan": "revise"}'])
def test_an_unclear_approval_answer_is_refused(text):
    with pytest.raises(ValueError):
        ResumeBody(**json.loads(text))


def test_clear_answers_are_taken():
    assert ResumeBody(decision="reject").decision == "reject"
    assert ResumeBody(plan="revise", feedback="x").plan == "revise"


def test_options_before_a_subcommand_are_known_for_other_tools(rules):
    check = rules("Deny(Bash(npm publish *))", "Deny(Bash(kubectl delete *))", "Deny(Bash(docker push *))")
    for command in ("npm --prefix app publish", "kubectl -n prod delete pod x", "docker --context prod push img"):
        assert check(command) == "deny"
    assert check("npm --prefix publish test") == "ask"
