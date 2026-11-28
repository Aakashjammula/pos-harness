"""Shell commands run inside a bubblewrap sandbox scoped to the folder."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from pos.sandbox import SandboxedShellBackend

pytestmark = pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap not installed")


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    (root / ".env").write_text("API_KEY=sk-secret\n")
    (root / "sub").mkdir()
    (root / "sub" / ".env.local").write_text("TOKEN=t-secret\n")
    (root / "app.py").write_text("print('hi')\n")
    (tmp_path / "outside.txt").write_text("not yours\n")
    return root


def sh(folder: Path, command: str, network: bool = False) -> str:
    backend = SandboxedShellBackend(root_dir=str(folder), env={"PATH": os.environ["PATH"]}, network=network)
    return backend.execute(command).output


def test_commands_run_in_the_folder(folder):
    assert sh(folder, "python3 app.py").strip() == "hi"


def test_can_write_inside_the_folder(folder):
    sh(folder, "echo made > new.txt")
    assert (folder / "new.txt").read_text().strip() == "made"


def test_cannot_see_or_write_next_to_the_folder(folder):
    out = sh(folder, "cat ../outside.txt; echo x > ../evil.txt")
    assert "not yours" not in out
    assert not (folder.parent / "evil.txt").exists()


def test_env_files_read_as_empty(folder):
    out = sh(folder, "cat .env sub/.env.local; echo end")
    assert "sk-secret" not in out and "t-secret" not in out
    assert "end" in out


def test_home_secrets_are_hidden(folder):
    home = Path.home()
    out = sh(folder, f"ls -a {home} 2>&1; ls {home}/.ssh 2>&1")
    assert ".ssh" not in out.splitlines()[0:50] or "No such file" in out


def test_server_environment_is_not_readable(folder, monkeypatch):
    monkeypatch.setenv("POS_TEST_SECRET", "hunter2")
    out = sh(folder, "cat /proc/*/environ 2>/dev/null | tr '\\0' '\\n' | grep -c hunter2 || true")
    assert out.strip() in ("0", "")


def test_no_network_by_default(folder):
    out = sh(folder, "python3 -c \"import socket; print([n for _, n in socket.if_nameindex()])\"")
    assert out.strip() == "['lo']"


def test_network_when_allowed(folder):
    out = sh(folder, "python3 -c \"import socket; print(len(socket.if_nameindex()))\"", network=True)
    assert int(out.strip()) > 1


def test_host_sockets_under_run_are_hidden(folder):
    out = sh(folder, f"ls -A /run/user/{os.getuid()} 2>&1 | head -3; ls /run/docker.sock 2>&1")
    assert "bus" not in out and "docker.sock" not in out.replace("cannot access '/run/docker.sock'", "")


def test_secret_folders_inside_the_folder_are_hidden(folder):
    (folder / ".ssh").mkdir()
    (folder / ".ssh" / "id_x").write_text("PRIVATE\n")
    (folder / ".aws").mkdir()
    (folder / ".aws" / "credentials").write_text("AWS_SECRET\n")
    out = sh(folder, "cat .ssh/id_x .aws/credentials 2>&1; echo end")
    assert "PRIVATE" not in out and "AWS_SECRET" not in out


def test_status_reports_a_missing_bubblewrap(monkeypatch):
    from pos import sandbox

    sandbox.status.cache_clear()
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: None)
    st = sandbox.status()
    assert not st.ok and "bubblewrap" in st.reason
    sandbox.status.cache_clear()


def test_required_sandbox_refuses_to_run_unsandboxed(folder, monkeypatch):
    from pos import config, sandbox

    monkeypatch.setattr(sandbox, "status", lambda: sandbox.SandboxStatus(False, "bubblewrap is not installed"))
    monkeypatch.setattr(config, "REQUIRE_SANDBOX", True)
    out = sh(folder, "echo should-not-run")
    assert "should-not-run" not in out and "not sandboxed" in out.lower()
