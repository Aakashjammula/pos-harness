"""`pos autostart`: start pos when you sign in, so scheduled tasks run.

    pos autostart           turn it on
    pos autostart --off     turn it off
    pos autostart --print   show what it would write, change nothing

Windows: a small .cmd in your Startup folder (no admin rights needed; Task
Scheduler's "at logon" trigger needs them). It starts pos minimised, with
no browser window. Linux: a systemd user unit, enabled with systemctl.
macOS: a LaunchAgent, loaded with launchctl.

pos starts in the folder `pos autostart` was run from, so it finds the same
.env as when you start it by hand there.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

NAME = "pos"
LABEL = "dev.pos.server"


@dataclass(frozen=True)
class Plan:
    """What turning autostart on writes, and the commands that follow."""

    path: Path
    content: str
    after_on: list[list[str]]
    before_off: list[list[str]]


def pos_command() -> list[str]:
    """How to start this pos: its `pos` script, else this Python running it."""
    here = Path(sys.executable).parent
    for name in ("pos.exe", "pos"):
        for folder in (here, here / "Scripts", here / "bin"):
            if (folder / name).is_file():
                return [str(folder / name)]
    found = shutil.which("pos")
    if found:
        return [found]
    return [sys.executable, "-c", "from pos.cli import main; main()"]


def plan(platform: str | None = None, home: Path | None = None, cwd: Path | None = None,
         command: list[str] | None = None) -> Plan:
    """The file autostart writes on this system. Pure: tests pass every input."""
    platform = platform or sys.platform
    home = home or Path.home()
    cwd = cwd or Path.cwd()
    cmd = [*(command or pos_command()), "--no-browser"]
    if platform.startswith("win"):
        appdata = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
        path = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / f"{NAME}-autostart.cmd"
        quoted = " ".join(f'"{c}"' for c in cmd)
        content = (
            "@echo off\r\n"
            "rem Starts pos at sign-in. Remove with: pos autostart --off\r\n"
            f'cd /d "{cwd}"\r\n'
            f'start "pos" /min {quoted}\r\n'
        )
        return Plan(path, content, [], [])
    if platform == "darwin":
        path = home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        args = "".join(f"\n        <string>{_xml(c)}</string>" for c in cmd)
        content = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{LABEL}</string>
    <key>ProgramArguments</key>
    <array>{args}
    </array>
    <key>WorkingDirectory</key>
    <string>{_xml(str(cwd))}</string>
    <key>RunAtLoad</key>
    <true/>
    <key>StandardOutPath</key>
    <string>{_xml(str(home / "Library" / "Logs" / "pos.log"))}</string>
    <key>StandardErrorPath</key>
    <string>{_xml(str(home / "Library" / "Logs" / "pos.log"))}</string>
</dict>
</plist>
"""
        return Plan(path, content, [["launchctl", "load", "-w", str(path)]], [["launchctl", "unload", "-w", str(path)]])
    path = home / ".config" / "systemd" / "user" / f"{NAME}.service"
    exec_start = " ".join(_systemd_quote(c) for c in cmd)
    content = (
        "[Unit]\n"
        "Description=pos, the local agent (runs scheduled tasks)\n"
        "After=network-online.target\n\n"
        "[Service]\n"
        f"WorkingDirectory={cwd}\n"
        f"ExecStart={exec_start}\n"
        "Restart=on-failure\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )
    return Plan(
        path, content,
        [["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", "--now", f"{NAME}.service"]],
        [["systemctl", "--user", "disable", "--now", f"{NAME}.service"]],
    )


def _xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _systemd_quote(text: str) -> str:
    if not any(c in text for c in ' "\\'):
        return text
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _run(commands: list[list[str]]) -> list[str]:
    """Runs follow-up commands; returns the ones that failed, for the user to run."""
    failed = []
    for cmd in commands:
        try:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)  # noqa: S603 -- fixed commands
            if done.returncode != 0:
                failed.append(" ".join(cmd))
        except (OSError, subprocess.SubprocessError):
            failed.append(" ".join(cmd))
    return failed


def turn_on(p: Plan, run: bool = True) -> list[str]:
    p.path.parent.mkdir(parents=True, exist_ok=True)
    p.path.write_text(p.content, encoding="utf-8", newline="")
    return _run(p.after_on) if run else []


def turn_off(p: Plan, run: bool = True) -> bool:
    """Removes it. Returns whether there was anything to remove."""
    if not p.path.exists():
        return False
    failed = _run(p.before_off) if run else []
    p.path.unlink()
    if failed:
        print("Also run: " + "; ".join(failed))
    return True


def main(argv: list[str]) -> None:
    p = plan()
    if "--print" in argv:
        print(f"# {p.path}\n{p.content}")
        for cmd in p.after_on:
            print("then: " + " ".join(cmd))
        return
    if "--off" in argv:
        if turn_off(p):
            print(f"pos won't start at sign-in any more (removed {p.path}).")
        else:
            print("pos wasn't set to start at sign-in.")
        return
    failed = turn_on(p)
    print(f"pos will start at sign-in, without opening a browser ({p.path}).")
    print("Open it at http://127.0.0.1:8000. Undo with: pos autostart --off")
    if failed:
        print("Couldn't run these; run them yourself: " + "; ".join(failed))
