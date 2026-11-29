#!/usr/bin/env python3
"""Build a new .docx from a JSON description using python-docx.

JSON shape (every key optional except "blocks"):
{
  "page":   {"size": "letter"|"a4", "orientation": "portrait"|"landscape", "margin_in": 1},
  "font":   {"name": "Calibri", "size": 11},
  "header": "text", "footer": "text", "page_numbers": true,
  "blocks": [
    {"type": "title", "text": "Report"},
    {"type": "heading", "text": "Intro", "level": 1},
    {"type": "paragraph", "text": "Plain text", "align": "left|center|right|justify",
     "bold": false, "italic": false, "size": 11, "color": "1F4E79", "style": "Quote"},
    {"type": "paragraph", "runs": [{"text": "Bold ", "bold": true}, {"text": "link", "link": "https://x.org"}]},
    {"type": "bullets",  "items": ["a", {"text": "nested", "level": 2}]},  # level 1-9,
    {"type": "numbered", "items": ["one", "two"]},
    {"type": "table", "rows": [["H1", "H2"], ["a", "b"]], "header": true,
     "widths_in": [2, 4], "style": "Table Grid"},
    {"type": "image", "path": "chart.png", "width_in": 5, "caption": "Figure 1"},
    {"type": "page_break"}, {"type": "hr"}, {"type": "toc"}
  ]
}
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _ooxml import die  # noqa: E402

try:
    import docx
    from docx.enum.section import WD_ORIENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor
except ImportError:
    die("python-docx is not installed (pip install python-docx)")

ALIGN = {"left": WD_ALIGN_PARAGRAPH.LEFT, "center": WD_ALIGN_PARAGRAPH.CENTER,
         "right": WD_ALIGN_PARAGRAPH.RIGHT, "justify": WD_ALIGN_PARAGRAPH.JUSTIFY}


def add_field(paragraph, instr):
    """Append a complex field (e.g. PAGE, TOC) to a paragraph."""
    def fld(kind):
        r = OxmlElement("w:r")
        f = OxmlElement("w:fldChar")
        f.set(qn("w:fldCharType"), kind)
        r.append(f)
        return r
    paragraph._p.append(fld("begin"))
    r = OxmlElement("w:r")
    t = OxmlElement("w:instrText")
    t.set(qn("xml:space"), "preserve")
    t.text = " %s " % instr
    r.append(t)
    paragraph._p.append(r)
    paragraph._p.append(fld("separate"))
    r = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = "1" if instr.startswith("PAGE") else "Right-click to update table of contents."
    r.append(t)
    paragraph._p.append(r)
    paragraph._p.append(fld("end"))


def add_hyperlink(paragraph, text, url, spec):
    rid = paragraph.part.relate_to(url, docx.opc.constants.RELATIONSHIP_TYPE.HYPERLINK,
                                   is_external=True)
    h = OxmlElement("w:hyperlink")
    h.set(qn("r:id"), rid)
    r = OxmlElement("w:r")
    rpr = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), spec.get("color", "0563C1"))
    u = OxmlElement("w:u")
    u.set(qn("w:val"), "single")
    rpr.append(color)
    rpr.append(u)
    r.append(rpr)
    t = OxmlElement("w:t")
    t.text = text
    t.set(qn("xml:space"), "preserve")
    r.append(t)
    h.append(r)
    paragraph._p.append(h)


def style_run(run, spec):
    if spec.get("bold"):
        run.bold = True
    if spec.get("italic"):
        run.italic = True
    if spec.get("underline"):
        run.underline = True
    if spec.get("size"):
        run.font.size = Pt(float(spec["size"]))
    if spec.get("font"):
        run.font.name = spec["font"]
    if spec.get("color"):
        run.font.color.rgb = RGBColor.from_string(spec["color"].lstrip("#").upper())


def fill_paragraph(p, block):
    runs = block.get("runs")
    if runs is None:
        runs = [dict(block, text=block.get("text", ""))]
    for spec in runs:
        if isinstance(spec, str):
            spec = {"text": spec}
        if spec.get("link"):
            add_hyperlink(p, spec.get("text", spec["link"]), spec["link"], spec)
        else:
            style_run(p.add_run(spec.get("text", "")), spec)
    if block.get("align"):
        if block["align"] not in ALIGN:
            raise ValueError("align must be one of %s" % ", ".join(ALIGN))
        p.alignment = ALIGN[block["align"]]


def style_or(doc, name, fallback):
    names = {s.name for s in doc.styles}
    return name if name in names else fallback


class Numbering:
    """Multi-level bullet/decimal lists. Each list block gets its own w:num,
    so numbered lists restart at 1."""

    BULLETS = ["\u2022", "o", "\u25aa"]

    def __init__(self, doc):
        self.el = doc.part.numbering_part.element
        self.abstract = {}

    def _next(self, tag, attr):
        vals = [int(e.get(qn(attr))) for e in self.el.findall(qn(tag))]
        return max(vals) + 1 if vals else 0

    def _abstract(self, numbered):
        if numbered in self.abstract:
            return self.abstract[numbered]
        aid = self._next("w:abstractNum", "w:abstractNumId")
        a = OxmlElement("w:abstractNum")
        a.set(qn("w:abstractNumId"), str(aid))
        mlt = OxmlElement("w:multiLevelType")
        mlt.set(qn("w:val"), "hybridMultilevel")
        a.append(mlt)
        for lvl in range(9):
            L = OxmlElement("w:lvl")
            L.set(qn("w:ilvl"), str(lvl))
            for tag, val in (("w:start", "1"),
                             ("w:numFmt", ["decimal", "lowerLetter", "lowerRoman"][lvl % 3] if numbered else "bullet"),
                             ("w:lvlText", "%%%d." % (lvl + 1) if numbered else self.BULLETS[lvl % 3]),
                             ("w:lvlJc", "left")):
                e = OxmlElement(tag)
                e.set(qn("w:val"), val)
                L.append(e)
            ppr = OxmlElement("w:pPr")
            ind = OxmlElement("w:ind")
            ind.set(qn("w:left"), str(720 * (lvl + 1)))
            ind.set(qn("w:hanging"), "360")
            ppr.append(ind)
            L.append(ppr)
            a.append(L)
        first_num = self.el.find(qn("w:num"))  # abstractNums must precede nums
        if first_num is not None:
            first_num.addprevious(a)
        else:
            self.el.append(a)
        self.abstract[numbered] = aid
        return aid

    def new_list(self, numbered):
        nid = self._next("w:num", "w:numId") or 1
        num = OxmlElement("w:num")
        num.set(qn("w:numId"), str(nid))
        a = OxmlElement("w:abstractNumId")
        a.set(qn("w:val"), str(self._abstract(numbered)))
        num.append(a)
        if numbered:  # nums sharing an abstractNum continue counting unless overridden
            o = OxmlElement("w:lvlOverride")
            o.set(qn("w:ilvl"), "0")
            so = OxmlElement("w:startOverride")
            so.set(qn("w:val"), "1")
            o.append(so)
            num.append(o)
        self.el.append(num)
        return nid


def set_num(paragraph, num_id, level):
    ppr = paragraph._p.get_or_add_pPr()
    num_pr = OxmlElement("w:numPr")
    il = OxmlElement("w:ilvl")
    il.set(qn("w:val"), str(level))
    ni = OxmlElement("w:numId")
    ni.set(qn("w:val"), str(num_id))
    num_pr.append(il)
    num_pr.append(ni)
    ppr.append(num_pr)


def add_list(doc, block, numbering):
    numbered = block["type"] == "numbered"
    num_id = numbering.new_list(numbered)
    style = style_or(doc, "List Paragraph", None)
    for item in block.get("items", []):
        if isinstance(item, str):
            item = {"text": item}
        level = max(1, min(9, int(item.get("level", 1))))
        p = doc.add_paragraph(style=style)
        fill_paragraph(p, item)
        set_num(p, num_id, level - 1)


def add_table(doc, block):
    rows = block.get("rows") or []
    if not rows:
        raise ValueError("table needs non-empty 'rows'")
    ncols = max(len(r) for r in rows)
    table = doc.add_table(rows=len(rows), cols=ncols)
    table.style = style_or(doc, block.get("style", "Table Grid"), None)
    widths = block.get("widths_in")
    for ri, row in enumerate(rows):
        for ci in range(ncols):
            cell = table.cell(ri, ci)
            value = row[ci] if ci < len(row) else ""
            cell.text = "" if value is None else str(value)
            if block.get("header", True) and ri == 0:
                for run in cell.paragraphs[0].runs:
                    run.bold = True
            if widths and ci < len(widths):
                cell.width = Inches(float(widths[ci]))
    if widths:
        table.autofit = False
        for ci, col in enumerate(table.columns):
            if ci < len(widths):
                col.width = Inches(float(widths[ci]))
    if block.get("header", True):  # repeat header row on each page
        trpr = table.rows[0]._tr.get_or_add_trPr()
        h = OxmlElement("w:tblHeader")
        trpr.append(h)


def add_hr(doc):
    p = doc.add_paragraph()
    ppr = p._p.get_or_add_pPr()
    bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    for k, v in (("val", "single"), ("sz", "6"), ("space", "1"), ("color", "auto")):
        bottom.set(qn("w:" + k), v)
    bdr.append(bottom)
    ppr.append(bdr)


def setup_page(doc, page):
    sec = doc.sections[0]
    size = (page.get("size") or "letter").lower()
    if size == "a4":
        sec.page_width, sec.page_height = Inches(8.27), Inches(11.69)
    elif size == "letter":
        sec.page_width, sec.page_height = Inches(8.5), Inches(11)
    else:
        raise ValueError("page.size must be letter or a4")
    if (page.get("orientation") or "portrait") == "landscape":
        sec.orientation = WD_ORIENT.LANDSCAPE
        sec.page_width, sec.page_height = sec.page_height, sec.page_width
    m = page.get("margin_in")
    if m is not None:
        for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
            setattr(sec, side, Inches(float(m)))


def build(spec, base_dir, template=None):
    doc = docx.Document(template) if template else docx.Document()
    if template:  # keep styles, drop template body content
        body = doc.element.body
        for child in list(body):
            if child.tag != qn("w:sectPr"):
                body.remove(child)
    setup_page(doc, spec.get("page") or {})
    font = spec.get("font") or {}
    normal = doc.styles["Normal"]
    if font.get("name"):
        normal.font.name = font["name"]
        rpr = normal.element.get_or_add_rPr()
        fonts = rpr.find(qn("w:rFonts"))
        if fonts is not None:
            fonts.set(qn("w:eastAsia"), font["name"])
    if font.get("size"):
        normal.font.size = Pt(float(font["size"]))
    sec = doc.sections[0]
    if spec.get("header"):
        sec.header.paragraphs[0].text = spec["header"]
    if spec.get("footer") or spec.get("page_numbers"):
        fp = sec.footer.paragraphs[0]
        if spec.get("footer"):
            fp.add_run(spec["footer"] + ("   " if spec.get("page_numbers") else ""))
        if spec.get("page_numbers"):
            fp.add_run("Page ")
            add_field(fp, "PAGE")
        fp.alignment = WD_ALIGN_PARAGRAPH.CENTER

    numbering = Numbering(doc)
    for i, block in enumerate(spec.get("blocks") or []):
        kind = block.get("type")
        try:
            if kind == "title":
                doc.add_heading(block.get("text", ""), level=0)
            elif kind == "heading":
                level = int(block.get("level", 1))
                if not 1 <= level <= 9:
                    raise ValueError("heading level must be 1-9")
                doc.add_heading(block.get("text", ""), level=level)
            elif kind == "paragraph":
                style = block.get("style")
                p = doc.add_paragraph(style=style_or(doc, style, None) if style else None)
                fill_paragraph(p, block)
            elif kind in ("bullets", "numbered"):
                add_list(doc, block, numbering)
            elif kind == "table":
                add_table(doc, block)
            elif kind == "image":
                path = block.get("path", "")
                if not os.path.isabs(path):
                    path = os.path.join(base_dir, path)
                if not os.path.isfile(path):
                    raise ValueError("image not found: %s" % path)
                doc.add_picture(path, width=Inches(float(block.get("width_in", 5))))
                doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
                if block.get("caption"):
                    style = style_or(doc, "Caption", None)
                    cp = doc.add_paragraph(block["caption"], style=style)
                    cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            elif kind == "page_break":
                doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
            elif kind == "hr":
                add_hr(doc)
            elif kind == "toc":
                add_field(doc.add_paragraph(), 'TOC \\o "1-3" \\h \\z \\u')
            else:
                raise ValueError("unknown block type %r" % kind)
        except (ValueError, KeyError, TypeError) as e:
            raise ValueError("block %d (%s): %s" % (i, kind, e))
    return doc


def main():
    ap = argparse.ArgumentParser(description="Create a .docx from a JSON spec.",
                                 epilog=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("spec", help="JSON file ('-' reads stdin)")
    ap.add_argument("output", help="output .docx path")
    ap.add_argument("--template", help="existing .docx whose styles to reuse (body is discarded)")
    a = ap.parse_args()
    try:
        if a.spec == "-":
            spec, base = json.load(sys.stdin), os.getcwd()
        else:
            with open(a.spec, encoding="utf-8") as fh:
                spec = json.load(fh)
            base = os.path.dirname(os.path.abspath(a.spec))
    except FileNotFoundError:
        die("spec not found: %s" % a.spec)
    except json.JSONDecodeError as e:
        die("invalid JSON: %s" % e)
    if not isinstance(spec, dict) or not isinstance(spec.get("blocks"), list):
        die('spec must be an object with a "blocks" list')
    try:
        doc = build(spec, base, a.template)
        doc.save(a.output)
    except ValueError as e:
        die(str(e))
    print(json.dumps({"ok": True, "output": a.output, "blocks": len(spec["blocks"])}))


if __name__ == "__main__":
    main()
