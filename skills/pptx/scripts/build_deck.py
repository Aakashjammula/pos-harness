#!/usr/bin/env python3
"""Build a .pptx from a JSON outline.

Outline (all keys optional except "slides"):
{
  "template": "brand.potx",            # use its layouts/fonts/colours; its own slides are dropped
  "size": "16:9",                      # "16:9" (13.33x7.5 in, default) or "4:3"; ignored with a template
  "theme": {"dark": "1B2A41", "accent": "E4572E", "text": "222222", "muted": "6B7280",
            "light": "FFFFFF", "font": "Arial", "heading_font": "Arial"},   # no-template decks only
  "slides": [
    {"type": "title",   "title": "Q3 Review", "subtitle": "Sales team, Oct 2026", "notes": "..."},
    {"type": "section", "title": "Results"},
    {"type": "bullets", "title": "Highlights", "bullets": ["Point", ["sub point", "sub"], "Point"],
     "image": "chart.png"},                        # image optional -> bullets left, image right
    {"type": "two_column", "title": "Before / after", "left_heading": "Before", "left": ["..."],
     "right_heading": "After", "right": ["..."]},
    {"type": "image",   "title": "Site photo", "image": "site.jpg", "caption": "North gate"},
    {"type": "stats",   "title": "By the numbers",
     "stats": [{"value": "42%", "label": "growth"}, {"value": "3.1M", "label": "users"}]},
    {"type": "table",   "title": "Budget", "rows": [["Item", "Cost"], ["Panels", "$120k"]]},
    {"type": "title",   "title": "Thank you"},
    {"layout": "Exact Template Layout Name", "placeholders": {"0": "title text", "1": ["a", "b"]}}
  ]
}
A nested list inside "bullets" is one level deeper. Every slide may have "notes" (speaker notes).
Image paths are relative to the outline file. Body text shrinks (28/24 pt down to 14 pt) to fit.
Most decks are easier with make.py (Markdown in); use this for stats slides or exact layouts.
"""
import argparse
import copy
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import die, estimate_height_in, open_pres, save_pres  # noqa: E402

from pptx import Presentation  # noqa: E402
from pptx.dml.color import RGBColor  # noqa: E402
from pptx.enum.shapes import PP_PLACEHOLDER  # noqa: E402
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # noqa: E402
from pptx.util import Emu, Inches, Pt  # noqa: E402

DEFAULT_THEME = {"dark": "1B2A41", "accent": "E4572E", "text": "222222", "muted": "6B7280",
                 "light": "FFFFFF", "tint": "F1F4F8", "soft": "C7D0DC", "font": "Arial", "heading_font": "Arial"}
TITLE_TYPES = (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE, PP_PLACEHOLDER.VERTICAL_TITLE)
BODY_TYPES = (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.VERTICAL_BODY,
              PP_PLACEHOLDER.VERTICAL_OBJECT)
# default python-pptx template layout indexes
L_TITLE, L_CONTENT, L_SECTION, L_TWO, L_TITLE_ONLY, L_BLANK = 0, 1, 2, 3, 5, 6


def rgb(hexstr):
    h = str(hexstr).lstrip("#")
    if len(h) != 6:
        die(f"colour must be 6 hex digits, got {hexstr!r}")
    try:
        return RGBColor.from_string(h.upper())
    except ValueError:
        die(f"bad colour {hexstr!r}")


def flatten(items, level=0):
    """["a", ["b", "c"], "d"] -> [("a",0), ("b",1), ("c",1), ("d",0)]"""
    out = []
    for it in items or []:
        if isinstance(it, list):
            out.extend(flatten(it, level + 1))
        else:
            out.append((str(it), min(level, 4)))
    return out


def scale_layouts(prs, fx):
    """Stretch master/layout shapes horizontally (default template is 4:3)."""
    from pptx.oxml.ns import qn
    parts = list(prs.slide_masters) + [l for m in prs.slide_masters for l in m.slide_layouts]
    for part in parts:
        for tag in ("a:off", "a:ext"):
            for el in part._element.iter(qn(tag)):
                k = "x" if tag == "a:off" else "cx"
                if el.get(k) is not None:
                    el.set(k, str(int(int(el.get(k)) * fx)))


def drop_all_slides(prs):
    sld_ids = prs.slides._sldIdLst
    for sid in list(sld_ids):
        rId = sid.rId
        sld_ids.remove(sid)  # remove the reference first, then the relationship
        prs.part.drop_rel(rId)


def find_layout(prs, name=None, want=None):
    layouts = [l for m in prs.slide_masters for l in m.slide_layouts]
    if name:
        for l in layouts:
            if l.name.strip().lower() == str(name).strip().lower():
                return l
        if str(name).isdigit() and int(name) < len(layouts):
            return layouts[int(name)]
        die(f"layout {name!r} not found; available: {[l.name for l in layouts]}")

    def types(l):
        return [p.placeholder_format.type for p in l.placeholders]

    def score(l):
        t = types(l)
        has_title = any(x in TITLE_TYPES for x in t)
        n_body = sum(1 for x in t if x in BODY_TYPES)
        nm = l.name.lower()
        if want == "title":
            return (PP_PLACEHOLDER.CENTER_TITLE in t) * 3 + (PP_PLACEHOLDER.SUBTITLE in t) * 2 + ("title slide" in nm)
        if want == "section":
            return ("section" in nm) * 3 + has_title
        if want == "two_column":
            return has_title + (n_body >= 2) * 3 + ("two" in nm)
        if want == "image":
            return has_title + (PP_PLACEHOLDER.PICTURE in t) * 3
        if want in ("title_only", "stats", "table"):
            return has_title * 2 + (n_body == 0) * 2 + ("title only" in nm)
        return has_title * 2 + (n_body == 1) * 2 + ("content" in nm)  # bullets
    return max(layouts, key=score)


def placeholders_by(slide, kinds):
    return [p for p in slide.placeholders if p.placeholder_format.type in kinds]


def set_paragraphs(tf, paras, size=None, color=None, font=None, bold=None, align=None, bullets=True):
    """Write [(text, level)] into a text frame, one paragraph each, via runs (keeps inherited style)."""
    tf.clear()
    for i, (text, level) in enumerate(paras):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.level = level
        if align is not None:
            p.alignment = align
        if not bullets:
            pPr = p._p.get_or_add_pPr()
            for old in pPr.findall("{http://schemas.openxmlformats.org/drawingml/2006/main}buNone"):
                pPr.remove(old)
            from lxml import etree
            etree.SubElement(pPr, "{http://schemas.openxmlformats.org/drawingml/2006/main}buNone")
            pPr.set("marL", "0")
            pPr.set("indent", "0")
        parts = re.split(r"\*\*(.+?)\*\*", text) if "**" in text else [text]
        for k, part in enumerate(parts):
            if not part:
                continue
            r = p.add_run()
            r.text = part
            f = r.font
            if size:
                f.size = Pt(size)
            if color is not None:
                f.color.rgb = color
            if font:
                f.name = font
            if bold is not None or k % 2:
                f.bold = True if k % 2 else bold


def _need(paras, width_in, size):
    return estimate_height_in([(t, l, size - 2 * l) for t, l in paras], width_in, size,
                              space_after_pt=size * 0.5)


def fit_size(paras, width_in, height_in, start, floor=14):
    """Largest size <= start (down to floor) whose estimated height fits. Returns (size, fits)."""
    size = start
    while size > floor and _need(paras, width_in, size) > height_in * 0.95:
        size -= 1
    return size, _need(paras, width_in, size) <= height_in * 1.02


def place(shape, left, top, width, height):
    shape.left, shape.top, shape.width, shape.height = Inches(left), Inches(top), Inches(width), Inches(height)


def add_picture_fit(slide, path, left, top, width, height, valign="middle"):
    pic = slide.shapes.add_picture(path, Inches(left), Inches(top))
    pic.name = os.path.basename(path)
    iw, ih = pic.width, pic.height
    scale = min(Inches(width) / iw, Inches(height) / ih)
    pic.width, pic.height = int(iw * scale), int(ih * scale)
    pic.left = Inches(left) + (Inches(width) - pic.width) // 2
    pic.top = Inches(top) + ((Inches(height) - pic.height) // 2 if valign == "middle" else 0)
    return pic


def no_autofit(tf):
    """Fixed font sizes: stop LibreOffice/PowerPoint from shrinking text on their own."""
    from pptx.enum.text import MSO_AUTO_SIZE
    tf.auto_size = MSO_AUTO_SIZE.NONE


def no_caps(tf):
    for p in tf.paragraphs:
        for r in p.runs:
            r.font._rPr.set("cap", "none")


def remove_empty_placeholders(slide):
    for p in list(slide.placeholders):
        if p.has_text_frame and not p.text_frame.text.strip():
            p._element.getparent().remove(p._element)


class Builder:
    def __init__(self, outline, base_dir, template):
        self.o = outline
        self.base = base_dir
        self.styled = template is None
        if template:
            self.prs = open_pres(template)
            drop_all_slides(self.prs)
        else:
            self.prs = Presentation()
            if outline.get("size", "16:9") == "16:9":
                fx = 13.333 / 10.0
                self.prs.slide_width = Emu(int(Inches(13.333)))
                scale_layouts(self.prs, fx)
            elif outline.get("size") != "4:3":
                die("size must be '16:9' or '4:3'")
        th = dict(DEFAULT_THEME, **(outline.get("theme") or {}))
        self.t = th
        self.W = self.prs.slide_width / 914400
        self.H = self.prs.slide_height / 914400
        self.M = 0.6  # outer margin, inches
        self.warnings = []
        self.n = 0

    # ---------- helpers ----------
    def img(self, p):
        path = p if os.path.isabs(p) else os.path.join(self.base, p)
        if not os.path.isfile(path):
            self.warn(f"image not found: {p}")
            return None
        return path

    def warn(self, msg):
        self.warnings.append(f"slide {self.n}: {msg}")

    def background(self, slide, hexcol):
        if self.styled:
            fill = slide.background.fill
            fill.solid()
            fill.fore_color.rgb = rgb(hexcol)

    def title(self, slide, text, dark=False, size=36, box=None):
        ph = placeholders_by(slide, TITLE_TYPES)
        if not ph:
            tb = slide.shapes.add_textbox(Inches(self.M), Inches(0.4), Inches(self.W - 2 * self.M), Inches(1.0))
            ph = [tb]
        t = ph[0]
        if self.styled:
            if box:
                place(t, *box)
            else:
                place(t, self.M, 0.4, self.W - 2 * self.M, 1.0)
            t.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE if box else MSO_ANCHOR.BOTTOM
            t.text_frame.word_wrap = True
            no_autofit(t.text_frame)
            color = rgb(self.t["light"] if dark else self.t["dark"])
            bw, bh = (box[2], box[3]) if box else (self.W - 2 * self.M, 1.0)
            size, fits = fit_size([(text, 0)], bw - 0.2, bh, size, floor=24)
            if not fits:
                self.warn("title too long; shorten it")
            set_paragraphs(t.text_frame, [(text, 0)], size=size, color=color,
                           font=self.t["heading_font"], bold=True, align=PP_ALIGN.LEFT)
            no_caps(t.text_frame)
        else:
            set_paragraphs(t.text_frame, [(text, 0)])
        return t

    def body(self, ph, items, box=None, start=24, heading=None):
        paras = flatten(items)
        if self.styled and box:
            place(ph, *box)
        tf = ph.text_frame
        tf.word_wrap = True
        w = (box[2] if box else ph.width / 914400) - 0.2
        h = (box[3] if box else ph.height / 914400) - 0.1
        if self.styled:
            no_autofit(tf)
            if start == 24 and len(paras) <= 6 and sum(len(t) for t, _ in paras) < 320:
                start = 28  # sparse slide: larger text
            size, fits = fit_size(paras, w, h, start)
            if not fits:
                self.warn("text overflows even at 14 pt; split the slide")
            set_paragraphs(tf, paras, size=size, color=rgb(self.t["text"]), font=self.t["font"])
            for p in tf.paragraphs:
                p.space_after = Pt(size * 0.5)
                if p.level:
                    for r in p.runs:
                        r.font.size = Pt(size - 2 * p.level)
                        r.font.color.rgb = rgb(self.t["muted"])
            tf.vertical_anchor = MSO_ANCHOR.TOP
        else:  # template: keep its styling, only shrink when the text would overflow
            size, fits = fit_size(paras, w, h, 28)
            set_paragraphs(tf, paras, size=size if size < 28 else None)
            if size < 28:
                no_autofit(tf)
            if not fits:
                self.warn("text overflows even at 14 pt; split the slide")
        if heading and self.styled:
            p = tf.paragraphs[0]
            new = copy.deepcopy(p._p)
            p._p.addprevious(new)
            hp = tf.paragraphs[0]
            for r in hp.runs:
                r.text = heading
                r.font.bold = True
                r.font.color.rgb = rgb(self.t["accent"])
            pPr = hp._p.get_or_add_pPr()
            from lxml import etree
            etree.SubElement(pPr, "{http://schemas.openxmlformats.org/drawingml/2006/main}buNone")
            pPr.set("marL", "0")
            pPr.set("indent", "0")

    # ---------- slide types ----------
    def s_title(self, s, slide):
        self.background(slide, self.t["dark"])
        self.title(slide, s.get("title", ""), dark=True, size=48,
                   box=(self.M + 0.2, self.H * 0.26, self.W - 2 * self.M - 0.4, 1.9))
        sub = placeholders_by(slide, (PP_PLACEHOLDER.SUBTITLE, PP_PLACEHOLDER.BODY))
        if sub and s.get("subtitle"):
            ph = sub[0]
            if self.styled:
                place(ph, self.M + 0.2, self.H * 0.26 + 2.0, self.W - 2 * self.M - 0.4, 1.2)
                ph.text_frame.vertical_anchor = MSO_ANCHOR.TOP
                no_autofit(ph.text_frame)
                set_paragraphs(ph.text_frame, [(s["subtitle"], 0)], size=24, color=rgb(self.t["soft"]),
                               font=self.t["font"], align=PP_ALIGN.LEFT, bullets=False)
            else:
                set_paragraphs(ph.text_frame, [(s["subtitle"], 0)])
        if self.styled:
            self.motif(slide, dark=True)

    def motif(self, slide, dark=False):
        """Repeated motif: a short accent block bottom-left on dark slides."""
        from pptx.enum.shapes import MSO_SHAPE
        shp = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(self.W - self.M - 0.35), Inches(self.H - self.M - 0.35),
                                     Inches(0.35), Inches(0.35))
        shp.fill.solid()
        shp.fill.fore_color.rgb = rgb(self.t["accent"])
        shp.line.fill.background()

    def s_section(self, s, slide):
        self.background(slide, self.t["dark"])
        self.title(slide, s.get("title", ""), dark=True, size=40,
                   box=(self.M + 0.2, self.H * 0.35, self.W - 2 * self.M - 0.4, 1.4))
        sub = placeholders_by(slide, (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.SUBTITLE))
        if sub and s.get("subtitle"):
            if self.styled:
                place(sub[0], self.M + 0.2, self.H * 0.35 + 1.5, self.W - 2 * self.M - 0.4, 0.9)
                sub[0].text_frame.vertical_anchor = MSO_ANCHOR.TOP
                no_autofit(sub[0].text_frame)
                set_paragraphs(sub[0].text_frame, [(s["subtitle"], 0)], size=24, color=rgb(self.t["soft"]),
                               font=self.t["font"], bullets=False)
            else:
                set_paragraphs(sub[0].text_frame, [(s["subtitle"], 0)])
        if self.styled:
            self.motif(slide, dark=True)

    def s_bullets(self, s, slide):
        self.background(slide, self.t["light"])
        self.title(slide, s.get("title", ""))
        body = placeholders_by(slide, BODY_TYPES)
        top, h = 1.6, self.H - 1.6 - self.M
        full_w = self.W - 2 * self.M
        img = self.img(s["image"]) if s.get("image") else None
        if img:
            pic_ph = placeholders_by(slide, (PP_PLACEHOLDER.PICTURE,))
            if pic_ph and not self.styled:
                if body:
                    self.body(body[0], s.get("bullets"))
                pic_ph[0].insert_picture(img)
                return
            left = self.M
            if not self.styled and body:  # template: split the layout's body box
                b = body[0]
                left, top, full_w, h = b.left / 914400, b.top / 914400, b.width / 914400, b.height / 914400
            text_w, gap = full_w * 0.52, 0.4
            if body:
                place(body[0], left, top, text_w, h)
                self.body(body[0], s.get("bullets"), box=(left, top, text_w, h) if self.styled else None)
            add_picture_fit(slide, img, left + text_w + gap, top + 0.1, full_w - text_w - gap, h - 0.1, valign="top")
        elif body:
            self.body(body[0], s.get("bullets"), box=(self.M, top, full_w, h) if self.styled else None)

    def s_two_column(self, s, slide):
        self.background(slide, self.t["light"])
        self.title(slide, s.get("title", ""))
        body = placeholders_by(slide, BODY_TYPES)
        if len(body) < 2:
            die("layout for two_column needs two body placeholders")
        top, h = 1.6, self.H - 1.6 - self.M
        gap = 0.5
        cw = (self.W - 2 * self.M - gap) / 2
        for i, side in enumerate(("left", "right")):
            box = (self.M + i * (cw + gap), top, cw, h) if self.styled else None
            self.body(body[i], s.get(side), box=box, heading=s.get(side + "_heading"))

    def s_image(self, s, slide):
        self.background(slide, self.t["light"])
        self.title(slide, s.get("title", ""))
        cap_h = 0.6 if s.get("caption") else 0
        top = 1.6
        h = self.H - top - self.M - cap_h
        pic_ph = placeholders_by(slide, (PP_PLACEHOLDER.PICTURE,))
        img = self.img(s.get("image") or "")
        if not img:
            pass
        elif pic_ph and not self.styled:
            pic_ph[0].insert_picture(img)
        else:
            add_picture_fit(slide, img, self.M, top, self.W - 2 * self.M, h)
        if s.get("caption") and img:
            tb = slide.shapes.add_textbox(Inches(self.M), Inches(self.H - self.M - cap_h + 0.05),
                                          Inches(self.W - 2 * self.M), Inches(cap_h))
            set_paragraphs(tb.text_frame, [(s["caption"], 0)], size=16,
                           color=rgb(self.t["muted"]), font=self.t["font"], align=PP_ALIGN.CENTER)

    def s_stats(self, s, slide):
        self.background(slide, self.t["light"])
        self.title(slide, s.get("title", ""))
        stats = s.get("stats") or []
        if not stats:
            return
        from pptx.enum.shapes import MSO_SHAPE
        n = min(len(stats), 4)
        gap = 0.4
        cw = (self.W - 2 * self.M - gap * (n - 1)) / n
        top, ch = 2.0, min(3.2, self.H - 2.0 - self.M)
        for i, st in enumerate(stats[:4]):
            x = self.M + i * (cw + gap)
            card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(top), Inches(cw), Inches(ch))
            card.adjustments[0] = 0.06
            card.fill.solid()
            card.fill.fore_color.rgb = rgb(self.t["tint"])
            card.line.fill.background()
            tf = card.text_frame
            tf.word_wrap = True
            tf.vertical_anchor = MSO_ANCHOR.MIDDLE
            vsize = 54 if cw > 3 else 40
            set_paragraphs(tf, [(str(st.get("value", "")), 0), (str(st.get("label", "")), 0)],
                           size=vsize, color=rgb(self.t["accent"]), font=self.t["heading_font"],
                           bold=True, align=PP_ALIGN.CENTER, bullets=False)
            lab = tf.paragraphs[1].runs[0].font
            lab.size, lab.bold, lab.color.rgb = Pt(16), False, rgb(self.t["text"])

    def s_table(self, s, slide):
        """Table slide: rows[0] is the header row."""
        self.background(slide, self.t["light"])
        self.title(slide, s.get("title", ""))
        rows = [list(map(str, r)) for r in (s.get("rows") or []) if r]
        if not rows:
            self.warn("table has no rows")
            return
        ncol = max(len(r) for r in rows)
        rows = [r + [""] * (ncol - len(r)) for r in rows]
        top, w = 1.7, self.W - 2 * self.M
        avail = self.H - top - self.M
        size = 22 if len(rows) <= 6 else (18 if len(rows) <= 10 else 14)
        numre = re.compile(r"[-+$€£₹]?[\d.,]+%?[kKMB]?")
        numcol = [sum(bool(numre.fullmatch(r[j].strip())) for r in rows[1:]) > (len(rows) - 1) / 2
                  for j in range(ncol)]
        row_h = min(0.75, max(0.4, avail / len(rows)))
        if len(rows) * row_h > avail + 0.05:
            self.warn(f"table has {len(rows)} rows; too many for one slide, split it")
        gt = slide.shapes.add_table(len(rows), ncol, Inches(self.M), Inches(top), Inches(w),
                                    Inches(row_h * len(rows)))
        tbl = gt.table
        tblPr = tbl._tbl.tblPr
        for k in ("bandRow", "firstRow"):
            tblPr.set(k, "0")
        sid = tblPr.find("{http://schemas.openxmlformats.org/drawingml/2006/main}tableStyleId")
        if sid is not None:
            sid.text = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"  # "No Style, No Grid"
        for i, r in enumerate(rows):
            tbl.rows[i].height = Inches(row_h)
            for j, val in enumerate(r):
                c = tbl.cell(i, j)
                c.fill.solid()
                c.fill.fore_color.rgb = rgb(self.t["dark"] if i == 0 else (self.t["tint"] if i % 2 == 0 else self.t["light"]))
                c.vertical_anchor = MSO_ANCHOR.MIDDLE
                c.margin_left = c.margin_right = Inches(0.15)
                set_paragraphs(c.text_frame, [(val, 0)], size=size,
                               color=rgb(self.t["light"] if i == 0 else self.t["text"]), font=self.t["font"],
                               bold=(i == 0), align=PP_ALIGN.RIGHT if numcol[j] else PP_ALIGN.LEFT, bullets=False)

    def s_layout(self, s, slide):
        """Raw mode: fill placeholders of a named layout by idx."""
        phs = {str(p.placeholder_format.idx): p for p in slide.placeholders}
        for idx, val in (s.get("placeholders") or {}).items():
            ph = phs.get(str(idx))
            if ph is None:
                die(f"layout {slide.slide_layout.name!r} has no placeholder idx {idx}; has {sorted(phs)}")
            if isinstance(val, dict) and "image" in val:
                if not self.img(val["image"]):
                    continue
                if ph.placeholder_format.type == PP_PLACEHOLDER.PICTURE:
                    ph.insert_picture(self.img(val["image"]))
                else:
                    add_picture_fit(slide, self.img(val["image"]), ph.left / 914400, ph.top / 914400,
                                    ph.width / 914400, ph.height / 914400)
                    ph._element.getparent().remove(ph._element)
            else:
                set_paragraphs(ph.text_frame, flatten(val if isinstance(val, list) else [val]))

    def build(self):
        kinds = {"title": "title", "closing": "title", "section": "section", "bullets": "bullets",
                 "content": "bullets", "two_column": "two_column", "image": "image", "stats": "stats", "table": "table"}
        default_idx = {"title": L_TITLE, "section": L_SECTION, "bullets": L_CONTENT,
                       "two_column": L_TWO, "image": L_TITLE_ONLY, "stats": L_TITLE_ONLY,
                       "table": L_TITLE_ONLY}
        slides = self.o.get("slides")
        if not isinstance(slides, list) or not slides:
            die("outline needs a non-empty 'slides' list")
        for n, s in enumerate(slides, 1):
            self.n = n
            if not isinstance(s, dict):
                die(f"slide {n} must be an object")
            kind = kinds.get(s.get("type", "bullets" if "layout" not in s else ""), None)
            if "layout" in s and "placeholders" in s:
                kind = "layout"
            if kind is None:
                die(f"slide {n}: unknown type {s.get('type')!r}; use one of {sorted(kinds)}")
            if s.get("layout"):
                layout = find_layout(self.prs, name=s["layout"])
            elif self.styled:
                layout = self.prs.slide_layouts[default_idx[kind]]
            else:
                layout = find_layout(self.prs, want=kind)
            slide = self.prs.slides.add_slide(layout)
            getattr(self, "s_" + kind)(s, slide)
            remove_empty_placeholders(slide)
            if self.styled and kind not in ("title", "section"):
                tb = slide.shapes.add_textbox(Inches(self.W - self.M - 1.0), Inches(self.H - 0.5),
                                              Inches(1.0), Inches(0.35))
                tb.name = "Slide number"
                set_paragraphs(tb.text_frame, [(str(n), 0)], size=12, color=rgb(self.t["muted"]),
                               font=self.t["font"], align=PP_ALIGN.RIGHT, bullets=False)
            if s.get("notes"):
                slide.notes_slide.notes_text_frame.text = str(s["notes"])
        return self.prs


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("outline", help="JSON outline file ('-' for stdin)")
    ap.add_argument("output", help="output .pptx (or .potx)")
    ap.add_argument("--template", help="template .pptx/.potx (overrides the outline's 'template')")
    a = ap.parse_args()
    try:
        if a.outline == "-":
            outline, base = json.load(sys.stdin), os.getcwd()
        else:
            with open(a.outline, encoding="utf-8") as f:
                outline = json.load(f)
            base = os.path.dirname(os.path.abspath(a.outline))
    except FileNotFoundError:
        die(f"outline not found: {a.outline}")
    except json.JSONDecodeError as e:
        die(f"outline is not valid JSON: {e}")
    tmpl = a.template or outline.get("template")
    if tmpl and not os.path.isabs(tmpl) and not a.template:
        tmpl = os.path.join(base, tmpl)
    b = Builder(outline, base, tmpl)
    prs = b.build()
    save_pres(prs, a.output)
    for w in b.warnings:
        print("warn: " + w, file=sys.stderr)
    print(json.dumps({"output": a.output, "slides": len(prs.slides),
                      "size_in": [round(prs.slide_width / 914400, 2), round(prs.slide_height / 914400, 2)]}))


if __name__ == "__main__":
    main()
