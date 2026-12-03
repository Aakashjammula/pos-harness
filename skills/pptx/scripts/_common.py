"""Shared helpers for the pptx skill scripts (open, save, soffice, output)."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

PRES_CT = "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
TMPL_CT = "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml"
EMU_PER_INCH = 914400


def find_soffice():
    """LibreOffice's soffice: on PATH, else where its installers put it
    (the Windows installer doesn't add it to PATH)."""
    for name in ("soffice", "libreoffice"):
        path = shutil.which(name)
        if path:
            return path
    cands = ["/usr/lib/libreoffice/program/soffice", "/opt/libreoffice/program/soffice",
             "/Applications/LibreOffice.app/Contents/MacOS/soffice"]
    for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        if os.environ.get(var):
            # soffice.com is the console build: it waits, and passes output through.
            cands += [os.path.join(os.environ[var], "LibreOffice", "program", exe) for exe in ("soffice.com", "soffice.exe")]
    return next((c for c in cands if os.path.isfile(c)), None)


def die(msg, code=1):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


def emit(data, as_json=True):
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        print(data)


def inches(emu):
    return None if emu is None else round(emu / EMU_PER_INCH, 2)


def _swap_content_type(src_bytes, old, new):
    """Return zip bytes with the main content type swapped (pptx <-> potx)."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(src_bytes)) as zin, \
            zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        names = zin.namelist()
        order = ["[Content_Types].xml"] + [n for n in names if n != "[Content_Types].xml"]
        for name in order:
            data = zin.read(name)
            if name == "[Content_Types].xml":
                data = data.replace(old.encode(), new.encode())
            zout.writestr(name, data)
    return out.getvalue()


def open_pres(path):
    """Open a .pptx or .potx with python-pptx (templates are read via a content-type swap)."""
    try:
        from pptx import Presentation
    except ImportError:
        die("python-pptx is not installed (pip install python-pptx)")
    if not os.path.isfile(path):
        die(f"file not found: {path}")
    if not zipfile.is_zipfile(path):
        die(f"not a zip-based Office file (legacy .ppt? run convert.py first): {path}")
    with open(path, "rb") as f:
        raw = f.read()
    if TMPL_CT.encode() in raw or path.lower().endswith(".potx"):
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            ct = z.read("[Content_Types].xml")
        if TMPL_CT.encode() in ct:
            raw = _swap_content_type(raw, TMPL_CT, PRES_CT)
    try:
        return Presentation(io.BytesIO(raw))
    except Exception as e:  # noqa: BLE001
        die(f"python-pptx could not open {path}: {e}")


def save_pres(prs, path):
    """Save atomically; a .potx output keeps the template content type."""
    out_dir = os.path.dirname(os.path.abspath(path))
    os.makedirs(out_dir, exist_ok=True)
    buf = io.BytesIO()
    prs.save(buf)
    data = buf.getvalue()
    if path.lower().endswith(".potx"):
        data = _swap_content_type(data, PRES_CT, TMPL_CT)
    fd, tmp = tempfile.mkstemp(dir=out_dir, suffix=".tmp")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def is_hidden(slide):
    return slide._element.get("show") in ("0", "false")


def soffice_convert(src, fmt, outdir, timeout=180):
    """Run headless LibreOffice with a throwaway profile. Returns the output file path."""
    exe = find_soffice()
    if not exe:
        die("LibreOffice (soffice) is not installed")
    src = os.path.abspath(src)
    work = tempfile.mkdtemp(prefix="pptx-skill-")
    try:
        # LibreOffice picks the filter from the extension; give templates a .pptx name.
        base, ext = os.path.splitext(os.path.basename(src))
        feed = src
        if ext.lower() == ".potx":
            feed = os.path.join(work, base + ".pptx")
            with open(src, "rb") as f:
                data = _swap_content_type(f.read(), TMPL_CT, PRES_CT)
            with open(feed, "wb") as f:
                f.write(data)
        profile = Path(work, "profile").resolve().as_uri()  # file:///C:/... on Windows
        cmd = [exe, f"-env:UserInstallation={profile}", "--headless", "--norestore",
               "--nolockcheck", "--convert-to", fmt, "--outdir", os.path.abspath(outdir), feed]
        env = dict(os.environ)
        if sys.platform.startswith("linux"):
            env["SAL_USE_VCLPLUGIN"] = "svp"  # render with no display; Linux builds only
        try:
            res = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            die(f"soffice timed out after {timeout}s (is another LibreOffice stuck? sandbox blocking sockets?)")
        target_ext = fmt.split(":")[0]
        out = os.path.join(os.path.abspath(outdir), base + "." + target_ext)
        if res.returncode != 0 or not os.path.isfile(out):
            die(f"soffice failed (exit {res.returncode}): {res.stderr.strip() or res.stdout.strip()}")
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---- rough text-fit estimate (no font metrics; tuned for Arial/Calibri-like fonts) ----
AVG_CHAR_EM = 0.48   # average glyph width as a fraction of the font size (Arial measured ~0.46)
LINE_SPACING = 1.2   # line height as a multiple of the font size


def estimate_height_in(paragraphs, width_in, size_pt, indent_in=0.3, space_after_pt=None):
    """Estimate the height (inches) that paragraphs [(text, level, size_pt or None)] need
    when wrapped into a box width_in wide. Word-wraps greedily on average char width."""
    if space_after_pt is None:
        space_after_pt = 0.0
    total_pt = 0.0
    for text, level, psize in paragraphs:
        sz = psize or size_pt
        avail_pt = max((width_in - indent_in * (level + (1 if level else 0))) * 72, sz)
        char_pt = sz * AVG_CHAR_EM
        lines = 0
        for hard_line in (text or "").split("\n") or [""]:
            cur = 0.0
            n = 1
            for word in hard_line.split(" "):
                w = len(word) * char_pt
                add = w if cur == 0 else w + char_pt
                if cur + add > avail_pt and cur > 0:
                    n += 1
                    cur = w
                else:
                    cur += add
            lines += n
        total_pt += lines * sz * LINE_SPACING + space_after_pt
    return total_pt / 72.0
