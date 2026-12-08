#!/usr/bin/env python3
"""Print a Word document (.docx/.dotx/.docm/.doc/.odt/.rtf) as compact Markdown.

Output is capped at ~60 lines; longer documents are written in full to
<name>.read.md in the current folder and its path printed. --full prints all.
Uses pandoc when available; falls back to python-docx (paragraphs, headings,
lists and tables in document order). .doc/.rtf go through LibreOffice first.
"""
import _paths  # noqa: E402  -- /file means the open folder's file
_paths.fix_argv()

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _ooxml import die, open_python_docx  # noqa: E402


MAX_LINES = 60


def via_pandoc(path, fmt, track):
    src = path
    tmpdir = None
    if path.lower().endswith(".odt"):
        res = subprocess.run(["pandoc", path, "-f", "odt", "-t", "gfm" if fmt == "md" else "plain",
                              "--wrap=none"], capture_output=True, encoding="utf-8", errors="replace", timeout=120)
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip())
        return res.stdout
    if not path.lower().endswith(".docx"):  # pandoc keys off the extension
        tmpdir = tempfile.mkdtemp()
        src = os.path.join(tmpdir, "in.docx")
        shutil.copyfile(path, src)
    to = "gfm" if fmt == "md" else "plain"
    cmd = ["pandoc", src, "-s", "-f", "docx", "-t", to, "--wrap=none",
           "--track-changes=" + track]
    try:
        res = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=120)
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip())
    return res.stdout


def cell_text(cell):
    return " ".join(p.text.strip() for p in cell.paragraphs).replace("|", "\\|").strip()


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def list_is_numbered(doc, num_id, level):
    """Look up the list's number format in numbering.xml (bullet vs decimal etc.)."""
    try:
        root = doc.part.numbering_part.element
        for num in root.findall(W + "num"):
            if num.get(W + "numId") == num_id:
                aid = num.find(W + "abstractNumId").get(W + "val")
                for an in root.findall(W + "abstractNum"):
                    if an.get(W + "abstractNumId") == aid:
                        for lvl in an.findall(W + "lvl"):
                            if lvl.get(W + "ilvl") == str(level):
                                fmt = lvl.find(W + "numFmt")
                                return fmt is not None and fmt.get(W + "val") not in ("bullet", "none")
    except Exception:  # noqa: BLE001
        pass
    return False


def via_python_docx(path, fmt):
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = open_python_docx(path)
    out = []
    body = doc.element.body
    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(child, doc)
            text = p.text
            style = (p.style.name if p.style is not None else "") or ""
            if child.findall(".//" + W + "drawing"):
                text = (text + " ![image]").strip()
            num = child.find("./%spPr/%snumPr" % (W, W))
            is_list = num is not None or "List" in style
            if fmt == "md":
                if style.startswith("Heading") and style[-1:].isdigit():
                    text = "#" * int(style[-1]) + " " + text
                elif style == "Title":
                    text = "# " + text
                elif is_list:
                    level, numbered = 0, "Number" in style
                    if num is not None:
                        ilvl = num.find(W + "ilvl")
                        level = int(ilvl.get(W + "val")) if ilvl is not None else 0
                        nid = num.find(W + "numId")
                        numbered = list_is_numbered(doc, nid.get(W + "val") if nid is not None else None, level)
                    elif style[-1:].isdigit():
                        level = int(style[-1]) - 1
                    text = "  " * level + ("1. " if numbered else "- ") + text
            if not text.strip() and not (out and out[-1]):
                continue
            if out and out[-1] and not is_list:
                out.append("")
            out.append(text)
            if not is_list:
                out.append("")
        elif tag == "tbl":
            t = Table(child, doc)
            rows = [[cell_text(c) for c in row.cells] for row in t.rows]
            if not rows:
                continue
            if fmt == "md":
                width = max(len(r) for r in rows)
                rows = [r + [""] * (width - len(r)) for r in rows]
                out.append("| " + " | ".join(rows[0]) + " |")
                out.append("|" + " --- |" * width)
                for r in rows[1:]:
                    out.append("| " + " | ".join(r) + " |")
            else:
                for r in rows:
                    out.append("\t".join(r))
            out.append("")
    return "\n".join(out).rstrip() + "\n"


def compact(text):
    """Token-lean Markdown: no empty anchors, figures as ![](), one HTML table row per line."""
    text = re.sub(r'<span id="[^"]*" class="anchor"></span>|\{#[^}]*\}|</?u>', "", text)
    text = re.sub(r'<figure>\s*<img src="([^"]*)"[^>]*/>\s*(?:<figcaption>(?:<p>)?(.*?)(?:</p>)?</figcaption>)?\s*</figure>',
                  lambda m: "![%s](%s)" % (m.group(2) or "", m.group(1)), text, flags=re.S)
    text = re.sub(r"<colgroup>.*?</colgroup>\s*", "", text, flags=re.S)
    text = re.sub(r"</p>\s*<p>", "<br>", text)
    text = re.sub(r"(<t[hd][^>]*>)<p>|</p>(</t[hd]>)", r"\1\2", text)
    text = re.sub(r"<tr>.*?</tr>", lambda m: re.sub(r"\s*\n\s*", "", m.group(0)), text, flags=re.S)
    text = re.sub(r'<img src="([^"]*)"[^>]*/>', lambda m: "![%s](%s)" % (
        (re.search(r'alt="([^"]*)"', m.group(0)) or [None, ""])[1], m.group(1)), text)
    fm = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
    if fm:  # front matter -> one line
        text = " | ".join(l.strip() for l in fm.group(1).splitlines() if l.strip()) + "\n" + text[fm.end():]
    text = re.sub(r"^(\|.*\|)\n(?=\|[-:| ]+\|$)", lambda m: m.group(1).replace("**", "") + "\n",
                  text, flags=re.M)
    out = []
    for l in (l.rstrip() for l in text.splitlines()):
        if l or (out and out[-1]):
            out.append(l)
    return "\n".join(out).strip() + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", help=".docx/.dotx/.docm/.doc/.odt/.rtf file")
    ap.add_argument("--full", action="store_true", help="print everything, however long")
    ap.add_argument("--format", choices=["md", "text"], default="md", help="output format (default md)")
    ap.add_argument("--track-changes", choices=["accept", "reject", "all"], default="accept",
                    help="how to show tracked changes (pandoc only; 'all' marks them up)")
    ap.add_argument("--engine", choices=["auto", "pandoc", "python-docx"], default="auto")
    ap.add_argument("-o", "--output", help="write everything to this file instead")
    a = ap.parse_args()
    if not os.path.isfile(a.file):
        die("file not found: %s" % a.file)
    path, tmpdir = a.file, None
    if a.file.lower().endswith((".doc", ".rtf", ".wpd")):  # legacy: LibreOffice -> .docx
        import convert
        tmpdir = tempfile.mkdtemp(prefix="read-docx-")
        path = convert.soffice_convert(os.path.abspath(a.file), "docx", tmpdir, 180)

    text = None
    try:
        if a.engine in ("auto", "pandoc") and shutil.which("pandoc"):
            try:
                text = via_pandoc(path, a.format, a.track_changes)
            except Exception as e:  # noqa: BLE001
                if a.engine == "pandoc":
                    die("pandoc failed: %s" % e)
                print("note: pandoc failed (%s); using python-docx" % e, file=sys.stderr)
        elif a.engine == "pandoc":
            die("pandoc is not installed")
        if text is None:
            if path.lower().endswith(".odt"):
                die("reading .odt needs pandoc; convert it first: convert.py %s --to docx" % a.file)
            try:
                text = via_python_docx(path, a.format)
            except Exception as e:  # noqa: BLE001
                die("could not read %s: %s" % (a.file, e))
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)
    text = compact(text)
    lines = text.splitlines()
    if a.output or (not a.full and len(lines) > MAX_LINES):
        dest = a.output or os.path.splitext(os.path.basename(a.file))[0] + ".read." + (
            "md" if a.format == "md" else "txt")
        try:
            with open(dest, "w", encoding="utf-8") as fh:
                fh.write(text)
        except OSError:
            dest = os.path.join(tempfile.mkdtemp(prefix="read-docx-"), os.path.basename(dest))
            with open(dest, "w", encoding="utf-8") as fh:
                fh.write(text)
        if a.output:
            print("wrote %s (%d lines)" % (dest, len(lines)))
            return
        sys.stdout.write("\n".join(lines[:MAX_LINES - 5]) + "\n")
        print("... %d more lines. Full text: %s (grep it or use --full)" % (len(lines) - MAX_LINES + 5, dest))
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
