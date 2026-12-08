"""`pos autostart`: the file it writes on each system, on and off again.

Nothing here touches the real Startup folder, systemd or launchd: every
path is under tmp_path, and the follow-up commands are not run.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from pos import autostart

CMD = ["/opt/pos env/bin/pos"]


def test_windows_writes_a_startup_cmd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    p = autostart.plan("win32", home=tmp_path, cwd=Path("C:/work/pos"), command=[r"C:\pos\.venv\Scripts\pos.exe"])
    assert p.path == tmp_path / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "pos-autostart.cmd"
    assert 'cd /d "C:' in p.content
    assert 'start "pos" /min "C:\\pos\\.venv\\Scripts\\pos.exe" "--no-browser"' in p.content
    assert p.after_on == [] and p.before_off == []
    autostart.turn_on(p, run=False)
    assert p.path.read_bytes().count(b"\r\n") == 4  # a real .cmd, CRLF lines
    assert autostart.turn_off(p, run=False) is True
    assert not p.path.exists()
    assert autostart.turn_off(p, run=False) is False  # already off


def test_linux_writes_a_systemd_user_unit(tmp_path: Path):
    p = autostart.plan("linux", home=tmp_path, cwd=Path("/srv/pos"), command=CMD)
    assert p.path == tmp_path / ".config" / "systemd" / "user" / "pos.service"
    assert 'ExecStart="/opt/pos env/bin/pos" --no-browser' in p.content
    assert f"WorkingDirectory={Path('/srv/pos')}" in p.content and "WantedBy=default.target" in p.content
    assert ["systemctl", "--user", "enable", "--now", "pos.service"] in p.after_on
    autostart.turn_on(p, run=False)
    assert p.path.is_file()
    autostart.turn_off(p, run=False)
    assert not p.path.exists()


def test_macos_writes_a_launch_agent(tmp_path: Path):
    p = autostart.plan("darwin", home=tmp_path, cwd=Path("/Users/me/pos"), command=["/a&b/pos"])
    assert p.path == tmp_path / "Library" / "LaunchAgents" / "dev.pos.server.plist"
    assert "<string>/a&amp;b/pos</string>" in p.content and "<true/>" in p.content
    assert p.after_on[0][:2] == ["launchctl", "load"]


def test_print_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    autostart.main(["--print"])
    out = capsys.readouterr().out
    assert "--no-browser" in out
    assert not any(tmp_path.rglob("*pos*"))


def test_pos_command_finds_a_way_to_start_pos():
    cmd = autostart.pos_command()
    assert cmd and (Path(cmd[0]).name.lower().startswith("pos") or cmd[0] == sys.executable)
