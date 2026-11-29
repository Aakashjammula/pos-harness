#!/usr/bin/env python3
"""Convert documents with headless LibreOffice (or pandoc for Markdown).

Examples:
  convert.py old.doc --to docx          # legacy Word -> .docx
  convert.py report.docx --to pdf       # -> report.pdf
  convert.py notes.md --to pdf          # Markdown -> styled .docx (make.py) -> PDF
  convert.py report.docx --to md        # .docx -> Markdown via pandoc
LibreOffice always runs with a throwaway profile, so it works in sandboxes
and never clashes with a running LibreOffice.
"""
import _paths  # noqa: E402  -- /file means the open folder's file
_paths.fix_argv()

import argparse
import re
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _ooxml import die  # noqa: E402

SOFFICE_FILTERS = {"docx": "docx:MS Word 2007 XML", "pdf": "pdf", "odt": "odt", "doc": "doc:MS Word 97",
                   "rtf": "rtf", "txt": "txt:Text (encoded):UTF8", "html": "html"}
PANDOC_OUT = {"md": "gfm", "html": "html", "txt": "plain", "docx": "docx", "odt": "odt", "rtf": "rtf"}


def soffice_bin():
    for name in ("soffice", "libreoffice"):
        path = shutil.which(name)
        if path:
            return path
    die("LibreOffice (soffice) is not installed")


def run_soffice(args, timeout=180):
    """Run soffice headless with a fresh temporary user profile. Returns CompletedProcess."""
    profile = tempfile.mkdtemp(prefix="lo-profile-")
    env = dict(os.environ, SAL_USE_VCLPLUGIN="svp", HOME=os.environ.get("HOME", profile))
    cmd = [soffice_bin(), "-env:UserInstallation=file://" + profile, "--headless", "--norestore",
           "--nologo", "--nodefault", "--nolockcheck"] + list(args)
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        die("soffice timed out after %ss" % timeout)
    finally:
        shutil.rmtree(profile, ignore_errors=True)


def soffice_convert(src, fmt, outdir, timeout):
    res = run_soffice(["--convert-to", SOFFICE_FILTERS.get(fmt, fmt), "--outdir", outdir, src], timeout)
    out = os.path.join(outdir, os.path.splitext(os.path.basename(src))[0] + "." + fmt)
    if not os.path.isfile(out):
        die("soffice did not produce %s\n%s%s" % (out, res.stdout, res.stderr))
    return out


def pdf_pages(pdf):
    """Page count as text ("3 pages"), from the PDF's page objects."""
    try:
        with open(pdf, "rb") as fh:
            n = len(re.findall(rb"/Type\s*/Page(?!s)", fh.read()))
        return "%d page%s" % (n, "" if n == 1 else "s")
    except OSError:
        return "? pages"


def pandoc_convert(src, fmt, outdir):
    if not shutil.which("pandoc"):
        die("pandoc is not installed")
    out = os.path.join(outdir, os.path.splitext(os.path.basename(src))[0] + "." + fmt)
    res = subprocess.run(["pandoc", src, "-t", PANDOC_OUT[fmt], "--wrap=none", "-o", out],
                         capture_output=True, text=True)
    if res.returncode != 0:
        die("pandoc failed: " + res.stderr.strip())
    return out


def main():
    ap = argparse.ArgumentParser(description="Convert .docx/.doc/.odt/.rtf/.md to other formats.",
                                 epilog=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("--to", required=True, help="pdf, docx, odt, doc, rtf, txt, html or md")
    ap.add_argument("--outdir", help="output folder (default: next to input)")
    ap.add_argument("--timeout", type=int, default=180, help="seconds before giving up on soffice")
    a = ap.parse_args()
    src = os.path.abspath(a.input)
    if not os.path.isfile(src):
        die("file not found: %s" % a.input)
    fmt = a.to.lower().lstrip(".")
    outdir = os.path.abspath(a.outdir or os.path.dirname(src))
    os.makedirs(outdir, exist_ok=True)
    ext = os.path.splitext(src)[1].lower().lstrip(".")
    if ext == fmt and outdir == os.path.dirname(src):
        die("input is already .%s; give --outdir to re-save it through LibreOffice" % fmt)

    stem = os.path.splitext(os.path.basename(src))[0]
    if ext in ("md", "markdown"):  # Markdown goes through make.py's styled route
        if fmt not in ("docx", "pdf"):
            die("Markdown converts to docx or pdf")
        docx_out = os.path.join(outdir if fmt == "docx" else tempfile.mkdtemp(), stem + ".docx")
        cmd = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "make.py"), src, docx_out]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            die(res.stderr.strip() or res.stdout.strip())
        out = docx_out if fmt == "docx" else soffice_convert(docx_out, "pdf", outdir, a.timeout)
    elif fmt == "md":
        out = pandoc_convert(src, fmt, outdir)
    elif fmt in ("png", "jpg", "jpeg"):
        die("page images are not supported; check the text with read.py and the page count with --to pdf")
    else:
        out = soffice_convert(src, fmt, outdir, a.timeout)
    extra = " (%s)" % pdf_pages(out) if fmt == "pdf" else ""
    print("ok: %s%s" % (os.path.relpath(out), extra))


if __name__ == "__main__":
    main()
