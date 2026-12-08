"""Windows support: the agent's shell, paths, prompt and skills on Windows.

Most of these check the logic with Windows switched on by monkeypatch, so
they run (and guard it) on Linux CI too. The ones that run real commands
are Windows-only.
"""

from __future__ import annotations

import base64
import importlib
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from pos import agent, config, prompt, skills as skills_mod, winshell

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="runs real Windows shells")
SKILLS = Path(__file__).resolve().parent.parent / "skills"


# --- choosing and calling the shell ---------------------------------------


def test_bash_gets_python3_and_the_command_verbatim():
    args = winshell.argv("ls -la && echo \"it's\"", winshell.Shell("bash", "bash.exe"))
    assert args[:2] == ["bash.exe", "-c"]
    assert args[2].endswith("ls -la && echo \"it's\"")
    assert "python3()" in args[2]


def test_powershell_command_is_encoded_so_no_quote_is_mangled():
    command = "echo \"a 'b' `$c\""
    args = winshell.argv(command, winshell.Shell("powershell", "pwsh.exe"))
    assert args[-2] == "-EncodedCommand"
    script = base64.b64decode(args[-1]).decode("utf-16-le")
    assert command in script and "exit $LASTEXITCODE" in script


def test_cmd_runs_the_string_as_before():
    assert winshell.argv("dir /b", winshell.Shell("cmd", "cmd.exe")) == "dir /b"


def test_powershell_errors_come_back_as_text():
    err = ('#< CLIXML\r\n<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
           '<S S="Error">Get-Item : Cannot find path &apos;x&apos;_x000D__x000A_</S>'
           '<S S="warning">careful</S></Objs>')
    assert winshell.decode_clixml(err) == "Get-Item : Cannot find path 'x'\ncareful\n"
    assert winshell.decode_clixml("plain error\n") == "plain error\n"


def test_pos_shell_picks_the_shell(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("POS_SHELL", "cmd")
    winshell.shell.cache_clear()
    try:
        assert winshell.shell().kind == "cmd"
        pwsh = tmp_path / "pwsh.exe"
        pwsh.write_bytes(b"")
        monkeypatch.setenv("POS_SHELL", str(pwsh))
        winshell.shell.cache_clear()
        assert winshell.shell() == winshell.Shell("powershell", str(pwsh))
    finally:
        winshell.shell.cache_clear()


def test_never_picks_wsl_bash(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """System32\\bash.exe is WSL's launcher: Linux paths, no Windows PATH."""
    monkeypatch.setattr(winshell.shutil, "which", lambda name: None)
    for var in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        monkeypatch.setenv(var, str(tmp_path / "none"))
    assert winshell.git_bash() is None


# --- the shell's environment ------------------------------------------------


def test_windows_shell_env_uses_the_venvs_scripts_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(winshell, "IS_WINDOWS", True)
    monkeypatch.setattr(winshell, "shell", lambda: winshell.Shell("bash", "bash.exe"))
    monkeypatch.setattr(agent, "skill_runtime_dirs", lambda: [str(tmp_path / "venv")])
    monkeypatch.setenv("APPDATA", "C:/Users/me/AppData/Roaming")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "sk-secret")
    env = agent._shell_env()
    assert env["PATH"].split(os.pathsep)[0] == str(tmp_path / "venv" / "Scripts")
    assert env["APPDATA"] == "C:/Users/me/AppData/Roaming"  # npm, pip and uv need it
    assert env["PYTHONUTF8"] == "1" and env["MSYS_NO_PATHCONV"] == "1"
    assert "AZURE_OPENAI_API_KEY" not in env  # still no secrets


# --- paths ------------------------------------------------------------------


class _Request(SimpleNamespace):
    def override(self, **changes):
        return _Request(**{**self.__dict__, **changes})


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (r"C:\Users\me\proj\src\a.py", "/src/a.py"),
        ("c:/users/ME/proj/src/a.py", "/src/a.py"),  # Windows paths ignore case
        ("/c/Users/me/proj/src/a.py", "/src/a.py"),  # Git Bash's spelling
        (r"C:\Users\me\proj", "/"),
        (r"C:\Users\me\proj-other\a.py", r"C:\Users\me\proj-other\a.py"),
        ("/a/notes.txt", "/a/notes.txt"),  # a one-letter folder, not a drive
    ],
)
def test_windows_paths_become_the_tools_own(monkeypatch: pytest.MonkeyPatch, given: str, expected: str):
    monkeypatch.setattr(winshell, "IS_WINDOWS", True)
    middleware = agent.RealPathMiddleware("/")
    middleware.root = "C:/Users/me/proj"
    seen = {}
    middleware.wrap_tool_call(
        _Request(tool_call={"name": "read_file", "args": {"file_path": given}, "id": "1"}),
        lambda request: seen.update(request.tool_call["args"]),
    )
    assert seen["file_path"] == expected


def test_skill_folder_is_given_with_forward_slashes(tmp_path: Path):
    skill = tmp_path / "my skills" / "pdf"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: pdf\ndescription: d\n---\nRun scripts/pdf.py\n", encoding="utf-8")
    out = skills_mod.make_skill_tool(tmp_path / "my skills").invoke({"name": "pdf"})
    assert f"Skill folder: {skill.resolve().as_posix()}" in out
    assert "\\" not in out.split("Skill folder: ")[1].splitlines()[0]
    assert "quote it" in out


# --- the prompt ---------------------------------------------------------------


def test_unsandboxed_prompt_says_so_and_allows_network():
    text = prompt.system_prompt(network=True, sandboxed=False)
    assert "no sandbox" in text and "approves each command" in text
    assert "in a sandbox" not in text and "NO network" not in text


def test_sandboxed_prompt_is_unchanged():
    assert "in a sandbox" in prompt.system_prompt(network=False, sandboxed=True)


@pytest.mark.parametrize("kind", ["bash", "powershell", "cmd"])
def test_prompt_names_the_shell_in_use(kind: str):
    line = winshell.prompt_line(winshell.Shell(kind, "x"))
    assert {"bash": "Git Bash", "powershell": "PowerShell", "cmd": "cmd.exe"}[kind] in line
    assert "`python`" in line


def test_lmstudio_localhost_becomes_ipv4_on_windows(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config.sys, "platform", "win32")
    assert config._ipv4_loopback("http://localhost:1234/v1") == "http://127.0.0.1:1234/v1"
    assert config._ipv4_loopback("http://LocalHost/v1") == "http://127.0.0.1/v1"
    assert config._ipv4_loopback("http://192.168.1.5:1234/v1") == "http://192.168.1.5:1234/v1"
    monkeypatch.setattr(config.sys, "platform", "linux")
    assert config._ipv4_loopback("http://localhost:1234/v1") == "http://localhost:1234/v1"


# --- skills: LibreOffice where Windows installs it -----------------------------


@pytest.mark.parametrize(("skill", "module"), [("docx", "_ooxml"), ("pptx", "_common"), ("pdf", "_util"),
                                               ("xlsx", "soffice_run")])
def test_skills_find_libreoffice_in_program_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, skill, module):
    program = tmp_path / "LibreOffice" / "program"
    program.mkdir(parents=True)
    (program / "soffice.exe").write_bytes(b"")
    monkeypatch.syspath_prepend(str(SKILLS / skill / "scripts"))
    import shutil

    mod = importlib.import_module(module)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    # Hide a real LibreOffice in /usr/lib or /opt: only the fake one counts.
    isfile = os.path.isfile
    monkeypatch.setattr(os.path, "isfile", lambda p: str(p).startswith(str(tmp_path)) and isfile(p))
    for var in ("ProgramW6432", "ProgramFiles(x86)"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    assert mod.find_soffice() == str(program / "soffice.exe")
    sys.modules.pop(module, None)


def test_libreoffice_profile_is_a_valid_file_url(tmp_path: Path):
    sys.path.insert(0, str(SKILLS / "docx" / "scripts"))
    try:
        url = importlib.import_module("_ooxml").profile_url(tmp_path)
    finally:
        sys.path.pop(0)
        sys.modules.pop("_ooxml", None)
    assert url.startswith("file:///") and "\\" not in url


# --- real shells (Windows only) --------------------------------------------------


@windows_only
@pytest.mark.parametrize("kind", ["bash", "powershell", "cmd"])
def test_real_shell_runs_unicode_and_reports_exit_codes(kind: str, tmp_path: Path):
    path = {"bash": winshell.git_bash(), "powershell": winshell.powershell(), "cmd": "cmd.exe"}[kind]
    if not path:
        pytest.skip(f"no {kind} here")
    sh = winshell.Shell(kind, path)
    env = agent._shell_env()
    original = winshell.shell
    winshell.shell = lambda: sh  # type: ignore[assignment]
    try:
        code, out, _ = winshell.run('python -c "print(\'h\\u00e9llo \\u2713\')"', cwd=str(tmp_path), env=env, timeout=60)
        assert (code, out.strip()) == (0, "héllo ✓")
        code, _, _ = winshell.run('python -c "import sys; sys.exit(3)"', cwd=str(tmp_path), env=env, timeout=60)
        assert code == 3
    finally:
        winshell.shell = original  # type: ignore[assignment]


@windows_only
def test_python3_runs_pos_python_with_skill_libraries(tmp_path: Path):
    if winshell.shell().kind == "cmd":
        pytest.skip("cmd has no python3 shim")
    backend = agent.SandboxedShellBackend(root_dir=str(tmp_path), env=agent._shell_env())
    result = backend.execute('python3 -c "import openpyxl, pypdf; print(42)"')
    assert result.exit_code == 0 and result.output.strip() == "42"


@windows_only
def test_a_timed_out_command_is_killed_with_its_children(tmp_path: Path):
    import time

    backend = agent.SandboxedShellBackend(root_dir=str(tmp_path), env=agent._shell_env())
    start = time.monotonic()
    result = backend.execute('python -c "import subprocess, sys; subprocess.run([sys.executable, \'-c\', \'import time; time.sleep(60)\'])"', timeout=2)
    assert result.exit_code == 124
    assert time.monotonic() - start < 30
