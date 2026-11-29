"""Make a PDF from simple Markdown (used by `pdf.py create`).

  # Title  ## Heading  ### Sub   - bullet   1. item   | a | b | (pipe table, first row = header)
  **bold** *italic*  H~2~O  x^2^   ---page--- (page break)   ![](image.png)
"""
import os
import re
import sys

from _util import die


def inline(text):
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"\*(.+?)\*", r"<i>\1</i>", text)
    text = re.sub(r"\^(.+?)\^", r"<super>\1</super>", text)
    text = re.sub(r"~(.+?)~", r"<sub>\1</sub>", text)
    return text


def build(lines, styles, width, base_dir):
    from reportlab.lib import colors
    from reportlab.platypus import (Image, ListFlowable, ListItem, PageBreak, Paragraph, Spacer,
                                    Table, TableStyle)
    story, i = [], 0
    while i < len(lines):
        line = lines[i].rstrip()
        s = line.strip()
        if not s:
            i += 1
            continue
        if s == "---page---":
            story.append(PageBreak())
            i += 1
        elif s.startswith("#"):
            level = min(len(s) - len(s.lstrip("#")), 3)
            name = {1: "Title", 2: "Heading2", 3: "Heading3"}[level]
            story.append(Paragraph(inline(s[level:].strip()), styles[name]))
            i += 1
        elif s.startswith("![") and "](" in s:
            path = s[s.index("](") + 2:s.rindex(")")]
            if not os.path.isabs(path):
                path = os.path.join(base_dir, path)
            if not os.path.exists(path):
                die(f"image not found: {path}")
            img = Image(path)
            scale = min(1.0, width / img.imageWidth)
            img.drawWidth, img.drawHeight = img.imageWidth * scale, img.imageHeight * scale
            story += [img, Spacer(1, 8)]
            i += 1
        elif s.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                    rows.append(cells)
                i += 1
            ncol = max(len(r) for r in rows)
            rows = [r + [""] * (ncol - len(r)) for r in rows]
            cell = styles["BodyText"]
            data = [[Paragraph(inline(c), cell) for c in r] for r in rows]
            t = Table(data, colWidths=[width / ncol] * ncol, repeatRows=1)
            t.setStyle(TableStyle([
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dde4ee")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f5f5")]),
            ]))
            story += [t, Spacer(1, 10)]
        elif re.match(r"^(-|\*|\d+\.)\s", s):
            numbered = bool(re.match(r"^\d+\.", s))
            items = []
            while i < len(lines) and re.match(r"^(-|\*|\d+\.)\s", lines[i].strip()):
                txt = re.sub(r"^(-|\*|\d+\.)\s+", "", lines[i].strip())
                items.append(ListItem(Paragraph(inline(txt), styles["BodyText"])))
                i += 1
            story.append(ListFlowable(items, bulletType="1" if numbered else "bullet"))
            story.append(Spacer(1, 6))
        else:
            para = []
            while i < len(lines) and lines[i].strip() and not re.match(
                    r"^(#|\||-\s|\*\s|\d+\.\s|---page---|!\[)", lines[i].strip()):
                para.append(lines[i].strip())
                i += 1
            story.append(Paragraph(inline(" ".join(para)), styles["BodyText"]))
    return story


def create(source, out, pagesize="A4", title=None, author=""):
    from reportlab.lib.pagesizes import A4, letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import SimpleDocTemplate

    if source == "-":
        text, base = sys.stdin.read(), os.getcwd()
    else:
        try:
            with open(source, encoding="utf-8") as f:
                text = f.read()
        except FileNotFoundError:
            die(f"file not found: {source}")
        base = os.path.dirname(os.path.abspath(source))
    size = A4 if pagesize.upper() == "A4" else letter
    if not title:
        m = re.search(r"^# (.+)$", text, re.M)
        title = m.group(1).strip() if m else ""
    doc = SimpleDocTemplate(out, pagesize=size, leftMargin=2 * cm, rightMargin=2 * cm,
                            topMargin=2 * cm, bottomMargin=2 * cm, title=title, author=author)

    def footer(canvas, d):
        canvas.setFont("Helvetica", 8)
        canvas.drawRightString(size[0] - 2 * cm, 1.2 * cm, f"Page {d.page}")

    story = build(text.splitlines(), getSampleStyleSheet(), doc.width, base)
    if not story:
        die("input is empty")
    try:
        doc.build(story, onFirstPage=footer, onLaterPages=footer)
    except Exception as e:  # noqa: BLE001
        die(f"could not build PDF: {e}")
    return doc.page
