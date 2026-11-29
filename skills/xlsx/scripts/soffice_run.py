#!/usr/bin/env python3
"""Run LibreOffice (soffice) headless with a fresh, throwaway user profile.

Works offline and without a writable HOME. Usable as a library:

    from soffice_run import run_soffice
    code, out = run_soffice(["--convert-to", "pdf", "in.xlsx"], timeout=60)

or from the command line (everything after the script name goes to soffice):

    python soffice_run.py --convert-to csv --outdir out/ book.xlsx
"""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

# Registry settings written into the fresh profile:
#  - always recalculate formulas when loading xlsx/ods files
#  - no first-start wizard, no update checks, no macro prompts
_REGISTRY = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry"
           xmlns:xs="http://www.w3.org/2001/XMLSchema"
           xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="OOXMLRecalcMode" oor:op="fuse"><value>0</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="ODFRecalcMode" oor:op="fuse"><value>0</value></prop></item>
<item oor:path="/org.openoffice.Setup/Office"><prop oor:name="ooSetupInstCompleted" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Setup/Office/Factories/org.openoffice.Setup:Factory['com.sun.star.sheet.SpreadsheetDocument']"><prop oor:name="ooSetupFactoryWindowAttributes" oor:op="fuse"><value>0,0,800,600;1;</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Misc"><prop oor:name="FirstRun" oor:op="fuse"><value>false</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Jobs/Jobs/org.openoffice.Office.Jobs:Job['UpdateCheck']/Arguments"><prop oor:name="AutoCheckEnabled" oor:op="fuse"><value>false</value></prop></item>
</oor:items>
"""


def find_soffice():
    for name in ("soffice", "libreoffice"):
        path = shutil.which(name)
        if path:
            return path
    for cand in ("/usr/lib/libreoffice/program/soffice",
                 "/opt/libreoffice/program/soffice",
                 "/Applications/LibreOffice.app/Contents/MacOS/soffice"):
        if os.path.exists(cand):
            return cand
    return None


def make_profile(base_dir):
    """Create a minimal profile dir with our registry settings; return its file:// URL."""
    profile = Path(base_dir) / "profile"
    (profile / "user").mkdir(parents=True, exist_ok=True)
    (profile / "user" / "registrymodifications.xcu").write_text(_REGISTRY, encoding="utf-8")
    return profile.resolve().as_uri()


def soffice_env(work_dir):
    env = dict(os.environ)
    env["SAL_USE_VCLPLUGIN"] = "svp"          # headless rendering backend, no display needed
    home = env.get("HOME")
    if not home or not os.path.isdir(home) or not os.access(home, os.W_OK):
        env["HOME"] = str(work_dir)            # some builds touch $HOME even with a custom profile
    env.setdefault("TMPDIR", str(work_dir))
    return env


def run_soffice(args, timeout=120, profile_url=None):
    """Run soffice --headless with args. Returns (exit_code, combined_output).

    Raises FileNotFoundError if soffice is missing, subprocess.TimeoutExpired on timeout.
    """
    exe = find_soffice()
    if not exe:
        raise FileNotFoundError("soffice (LibreOffice) not found on PATH")
    work = tempfile.mkdtemp(prefix="soffice-")
    try:
        url = profile_url or make_profile(work)
        cmd = [exe, f"-env:UserInstallation={url}", "--headless", "--invisible",
               "--nologo", "--norestore", "--nodefault", "--nolockcheck"] + list(args)
        proc = subprocess.Popen(cmd, env=soffice_env(work), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # kill the whole process group: soffice spawns soffice.bin children
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, AttributeError):
                proc.kill()
            proc.communicate()
            raise
        return proc.returncode, out
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    try:
        code, out = run_soffice(sys.argv[1:])
    except FileNotFoundError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired:
        print("error: soffice timed out", file=sys.stderr)
        return 1
    sys.stdout.write(out)
    return code


if __name__ == "__main__":
    sys.exit(main())
