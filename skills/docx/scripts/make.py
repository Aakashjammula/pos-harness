#!/usr/bin/env python3
"""Markdown -> .docx in one step (pandoc with a clean default style; python-docx fallback).

  make.py doc.md out.docx [--template ref.docx] [--pdf]

Markdown supported: # headings, **bold**, *italic*, `code`, [links](url),
- / 1. lists (indent 2 spaces to nest), | pipe | tables |, ![caption](img.png),
> quotes, ``` code blocks ```, --- rule, and a line `\\pagebreak` (or
`---pagebreak---`) for a page break. Optional title block as front matter:
  ---
  title: Q3 Report
  subtitle: Draft
  author: Jane Doe
  date: 2026-01-31
  toc: true
  ---
Prints one line: ok: out.docx - 3 headings, 2 paragraphs, 1 table ...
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
from _ooxml import die  # noqa: E402

PAGEBREAK = re.compile(r"^\s*(\\pagebreak|\\newpage|---\s*pagebreak\s*---)\s*$", re.I)
BREAK_XML = '```{=openxml}\n<w:p><w:r><w:br w:type="page"/></w:r></w:p>\n```'
META_KEYS = ("title", "subtitle", "author", "date", "toc")


def split_front_matter(text):
    """Return (meta dict, body). Only simple `key: value` lines are understood."""
    m = re.match(r"\A---\s*\n(.*?)\n(---|\.\.\.)\s*\n", text, re.S)
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip().strip("'\"")
    if not any(k in meta for k in META_KEYS):
        return {}, text
    return meta, text[m.end():]


# ---------- pandoc route ----------

def default_reference(tmp):
    """Pandoc's reference.docx restyled: Calibri 11, dark-blue headings, modest spacing."""
    from docx import Document
    from docx.shared import Pt, RGBColor
    ref = os.path.join(tmp, "ref.docx")
    with open(ref, "wb") as fh:
        subprocess.run(["pandoc", "--print-default-data-file", "reference.docx"],
                       stdout=fh, check=True)
    doc = Document(ref)
    names = {s.name: s for s in doc.styles}

    def font(style, name, size=None, bold=None, color=None):
        f = style.font
        f.name = name
        rpr = style.element.get_or_add_rPr()
        fonts = rpr.find("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}rFonts")
        if fonts is not None:
            for k in ("ascii", "hAnsi", "eastAsia", "cs"):
                fonts.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}" + k, name)
            for k in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
                fonts.attrib.pop("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}" + k, None)
        if size:
            f.size = Pt(size)
        if bold is not None:
            f.bold = bold
        if color:
            f.color.rgb = RGBColor.from_string(color)

    for n in ("Normal", "Body Text", "First Paragraph", "Compact", "Block Text", "Table"):
        if n in names:
            font(names[n], "Calibri", 11)
    for n in ("Body Text", "First Paragraph"):
        if n in names:
            names[n].paragraph_format.space_before = Pt(0)
            names[n].paragraph_format.space_after = Pt(8)
    sizes = {1: 16, 2: 13, 3: 12, 4: 11, 5: 11, 6: 11}
    for lvl, sz in sizes.items():
        s = names.get("Heading %d" % lvl)
        if s:
            font(s, "Calibri", sz, True, "1F3864")
            s.font.italic = False
            s.paragraph_format.space_before = Pt(14 if lvl == 1 else 10)
            s.paragraph_format.space_after = Pt(4)
    for n, sz in (("Title", 24), ("Subtitle", 14)):
        if n in names:
            font(names[n], "Calibri", sz, n == "Title", "1F3864")
    for n in ("Author", "Date"):
        if n in names:
            font(names[n], "Calibri", 11, False, "404040")
    doc.save(ref)
    return ref


def via_pandoc(md, meta, src_dir, out, template):
    tmp = tempfile.mkdtemp(prefix="make-docx-")
    try:
        body = "\n".join(BREAK_XML if PAGEBREAK.match(l) else l for l in md.splitlines())
        head = ""
        if meta:
            head = "---\n" + "".join('%s: "%s"\n' % (k, meta[k].replace('"', '\\"'))
                                     for k in ("title", "subtitle", "author", "date") if meta.get(k)) + "---\n\n"
            if head == "---\n---\n\n":
                head = ""
        src = os.path.join(tmp, "in.md")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write(head + body + "\n")
        ref = template or default_reference(tmp)
        cmd = ["pandoc", src, "-f", "commonmark_x", "-t", "docx", "-o", out,
               "--reference-doc", ref, "--resource-path", src_dir or "."]
        if str(meta.get("toc", "")).lower() in ("true", "yes", "1"):
            cmd.append("--toc")
        res = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=180)
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip() or "pandoc failed")
        return [l.strip() for l in res.stderr.splitlines() if l.strip()]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def polish_tables(path):
    """Pandoc tables have no borders by default: add light grid lines and a bold header row."""
    import docx
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    doc = docx.Document(path)
    if not doc.tables:
        return
    for t in doc.tables:
        tblpr = t._tbl.tblPr
        for old in tblpr.findall(qn("w:tblBorders")):
            tblpr.remove(old)
        borders = OxmlElement("w:tblBorders")
        for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
            el = OxmlElement("w:" + side)
            for k, v in (("val", "single"), ("sz", "4"), ("space", "0"), ("color", "A6A6A6")):
                el.set(qn("w:" + k), v)
            borders.append(el)
        tblpr.append(borders)
        if t.rows and t.rows[0]._tr.find(qn("w:trPr")) is not None:  # pandoc header row
            for cell in t.rows[0].cells:
                for p in cell.paragraphs:
                    for r in p.runs:
                        r.bold = True
    doc.save(path)


# ---------- python-docx fallback ----------

INLINE = re.compile(r"(\*\*|__)(.+?)\1|(\*|_)(.+?)\3|`([^`]+)`|\[([^\]]+)\]\(([^)\s]+)\)")


def runs(text):
    out, pos = [], 0
    for m in INLINE.finditer(text):
        if m.start() > pos:
            out.append({"text": text[pos:m.start()]})
        if m.group(2) is not None:
            out.append({"text": m.group(2), "bold": True})
        elif m.group(4) is not None:
            out.append({"text": m.group(4), "italic": True})
        elif m.group(5) is not None:
            out.append({"text": m.group(5), "font": "Consolas"})
        else:
            out.append({"text": m.group(6), "link": m.group(7)})
        pos = m.end()
    if pos < len(text):
        out.append({"text": text[pos:]})
    return out or [{"text": ""}]


def plain(text):
    return "".join(r["text"] for r in runs(text))


def md_blocks(md, meta):
    blocks = []
    if meta.get("title"):
        blocks.append({"type": "title", "text": meta["title"]})
    for k in ("subtitle", "author", "date"):
        if meta.get(k):
            blocks.append({"type": "paragraph", "text": meta[k], "style": "Subtitle"})
    if str(meta.get("toc", "")).lower() in ("true", "yes", "1"):
        blocks.append({"type": "toc"})
    lines = md.splitlines()
    i, para = 0, []

    def flush():
        if para:
            blocks.append({"type": "paragraph", "runs": runs(" ".join(para))})
            para.clear()

    while i < len(lines):
        line = lines[i]
        s = line.strip()
        lm = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$", line)
        if not s:
            flush()
        elif PAGEBREAK.match(line):
            flush()
            blocks.append({"type": "page_break"})
        elif s.startswith("```"):
            flush()
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                blocks.append({"type": "paragraph", "runs": [{"text": lines[i], "font": "Consolas", "size": 10}]})
                i += 1
        elif re.match(r"^#{1,6}\s", s):
            flush()
            hashes = len(s) - len(s.lstrip("#"))
            blocks.append({"type": "heading", "level": hashes, "text": plain(s[hashes:].strip())})
        elif re.match(r"^(-{3,}|\*{3,}|_{3,})$", s):
            flush()
            blocks.append({"type": "hr"})
        elif re.match(r"^!\[[^\]]*\]\([^)]+\)", s):
            flush()
            m = re.match(r"^!\[([^\]]*)\]\(([^)\s]+)[^)]*\)(\{[^}]*\})?", s)
            blk = {"type": "image", "path": m.group(2), "width_in": 5.5}
            if m.group(1):
                blk["caption"] = m.group(1)
            wm = re.search(r"width\s*=\s*([\d.]+)\s*(in|%)", m.group(3) or "")
            if wm:
                blk["width_in"] = float(wm.group(1)) if wm.group(2) == "in" else 6.5 * float(wm.group(1)) / 100
            blocks.append(blk)
        elif s.startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|?[\s:|-]+\|[\s:|-]*$", lines[i + 1]):
            flush()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                if not re.match(r"^\s*\|?[\s:|-]+\|[\s:|-]*$", lines[i]) or not rows:
                    cells = [plain(c.strip()) for c in lines[i].strip().strip("|").split("|")]
                    rows.append(cells)
                i += 1
            blocks.append({"type": "table", "rows": rows})
            continue
        elif lm:
            flush()
            kind = "bullets" if lm.group(2) in "-*+" else "numbered"
            items = []
            while i < len(lines):
                m = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$", lines[i])
                if not m:
                    break
                items.append({"runs": runs(m.group(3)), "level": min(9, len(m.group(1).expandtabs(4)) // 2 + 1)})
                i += 1
            blocks.append({"type": kind, "items": items})
            continue
        elif s.startswith(">"):
            flush()
            blocks.append({"type": "paragraph", "runs": runs(s.lstrip("> ").strip()), "style": "Quote"})
        else:
            para.append(s)
        i += 1
    flush()
    return blocks


def via_python_docx(md, meta, src_dir, out, template):
    import create_docx
    blocks, warnings = md_blocks(md, meta), []
    for i, b in enumerate(blocks):
        if b["type"] == "image" and not os.path.isfile(os.path.join(src_dir or ".", b["path"])):
            warnings.append("image not found: %s (kept its description)" % b["path"])
            blocks[i] = {"type": "paragraph", "text": b.get("caption") or b["path"], "italic": True}
    doc = create_docx.build({"blocks": blocks}, src_dir or ".", template)
    doc.save(out)
    return warnings


# ---------- summary ----------

def summarize(path):
    import docx
    from docx.oxml.ns import qn
    doc = docx.Document(path)
    c = {"heading": 0, "paragraph": 0, "list item": 0, "table": len(doc.tables), "image": 0, "page break": 0}
    for p in doc.paragraphs:
        style = (p.style.name if p.style is not None else "") or ""
        xml = p._p
        c["image"] += len(xml.findall(".//" + qn("w:drawing")))
        c["page break"] += sum(1 for b in xml.iter(qn("w:br")) if b.get(qn("w:type")) == "page")
        if not p.text.strip():
            continue
        if style.startswith("Heading"):
            c["heading"] += 1
        elif xml.find("./" + qn("w:pPr") + "/" + qn("w:numPr")) is not None or "List" in style:
            c["list item"] += 1
        elif style not in ("Title", "Subtitle", "Author", "Date", "Caption", "Image Caption", "Table Caption"):
            c["paragraph"] += 1
    parts = ["%d %s%s" % (n, k, "" if n == 1 else "s")
             for k, n in c.items() if n or k in ("heading", "paragraph")]
    return ", ".join(parts)


def main():
    ap = argparse.ArgumentParser(description="Markdown -> .docx", epilog=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("markdown", help="Markdown file ('-' reads stdin)")
    ap.add_argument("output", help="output .docx")
    ap.add_argument("--template", help=".docx/.dotx whose styles (fonts, headings, margins) to use")
    ap.add_argument("--pdf", action="store_true", help="also write a PDF next to the .docx")
    ap.add_argument("--engine", choices=["auto", "pandoc", "python-docx"], default="auto")
    a = ap.parse_args()
    if a.markdown == "-":
        text, src_dir = sys.stdin.read(), os.getcwd()
    else:
        if not os.path.isfile(a.markdown):
            die("file not found: %s" % a.markdown)
        with open(a.markdown, encoding="utf-8") as fh:
            text = fh.read()
        src_dir = os.path.dirname(os.path.abspath(a.markdown))
    if not a.output.lower().endswith(".docx"):
        die("output must end in .docx")
    template = os.path.abspath(a.template) if a.template else None
    if template and not os.path.isfile(template):
        die("template not found: %s" % a.template)
    if template and template.lower().endswith((".dotx", ".dotm")):  # pandoc wants a .docx name
        tmpl_copy = os.path.join(tempfile.mkdtemp(prefix="make-tpl-"), "template.docx")
        shutil.copyfile(template, tmpl_copy)
        template = tmpl_copy
    out = os.path.abspath(a.output)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    meta, body = split_front_matter(text)

    warnings, engine = [], None
    if a.engine != "python-docx" and shutil.which("pandoc"):
        try:
            warnings = via_pandoc(body, meta, src_dir, out, template)
            if not template:
                polish_tables(out)
            engine = "pandoc"
        except Exception as e:  # noqa: BLE001
            if a.engine == "pandoc":
                die("pandoc failed: %s" % e)
            warnings = ["pandoc failed (%s); used python-docx" % str(e).splitlines()[0]]
    elif a.engine == "pandoc":
        die("pandoc is not installed")
    if engine is None:
        try:
            warnings += via_python_docx(body, meta, src_dir, out, template)
        except Exception as e:  # noqa: BLE001
            die("could not build %s: %s" % (a.output, e))
    line = "ok: %s - %s" % (a.output, summarize(out))
    if a.pdf:
        import convert
        pdf = convert.soffice_convert(out, "pdf", os.path.dirname(out), 180)
        line += "; pdf: %s (%s)" % (os.path.relpath(pdf), convert.pdf_pages(pdf))
    print(line)
    for w in warnings[:5]:
        print("warning: " + w.replace("[WARNING] ", ""))


if __name__ == "__main__":
    main()
