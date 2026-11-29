#!/usr/bin/env python3
"""Print a .pptx/.potx as compact Markdown: '## N. title', bullets, tables, '> notes'.

At most 40 lines (long lines and notes shortened) unless --full. --json gives everything.
"""
import _paths  # noqa: E402  -- /file means the open folder's file
_paths.fix_argv()

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import die, is_hidden, open_pres  # noqa: E402


def shape_texts(shape):
    """Yield text lines from a shape, recursing into groups and tables."""
    if shape.shape_type == 6 and hasattr(shape, "shapes"):  # group
        for s in shape.shapes:
            yield from shape_texts(s)
        return
    if getattr(shape, "has_table", False) and shape.has_table:
        for row in shape.table.rows:
            yield "| " + " | ".join(c.text.replace("\n", " ") for c in row.cells) + " |"
        return
    if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
        paras = [p for p in shape.text_frame.paragraphs if p.text.strip()]
        for p in paras:
            t = p.text.strip()
            yield ("  " * p.level + "- " + t) if len(paras) > 1 else t


def extract(path):
    prs = open_pres(path)
    slides = []
    for i, slide in enumerate(prs.slides, 1):
        title_shape = slide.shapes.title
        title = title_shape.text_frame.text.strip() if title_shape is not None and title_shape.has_text_frame else ""
        body = []
        for shape in slide.shapes:
            if title_shape is not None and shape.shape_id == title_shape.shape_id:
                continue
            if shape.name == "Slide number" or (shape.is_placeholder and shape.placeholder_format.type in
                                                (13, 15, 16)):  # slide number, footer, date
                continue
            body.extend(shape_texts(shape))
            if getattr(shape, "has_chart", False) and shape.has_chart:
                ch = shape.chart
                name = ch.chart_title.text_frame.text if ch.has_title else "chart"
                body.append(f"[chart: {name}]")
            if shape.shape_type == 13:
                body.append(f"![]({shape.name})")
        notes = ""
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = slide.notes_slide.notes_text_frame.text.strip()
        slides.append({"slide": i, "hidden": is_hidden(slide), "layout": slide.slide_layout.name,
                       "title": title, "text": body, "notes": notes})
    return slides


def to_markdown(slides, full=False):
    """Deck as make.py-style Markdown: '## title', '- bullets', '> notes'."""
    out = []
    for s in slides:
        flag = " (hidden)" if s["hidden"] else ""
        out.append(f"## {s['slide']}. {s['title'] or '(no title)'}{flag}")
        out.extend(s["text"] if full else [t if len(t) <= 160 else t[:157] + "..." for t in s["text"]])
        if s["notes"]:
            notes = " ".join(s["notes"].split())
            out.append("> " + (notes if full or len(notes) <= 120 else notes[:117] + "..."))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("deck", help=".pptx or .potx file")
    ap.add_argument("--full", action="store_true", help="no line limit, no truncation")
    ap.add_argument("--max-lines", type=int, default=40)
    ap.add_argument("--json", action="store_true", help="structured JSON (layouts, hidden flag, all text)")
    a = ap.parse_args()
    if not os.path.isfile(a.deck):
        die(f"file not found: {a.deck}")
    slides = extract(a.deck)
    if a.json:
        import json
        print(json.dumps(slides, indent=2, ensure_ascii=False))
        return
    lines = to_markdown(slides, a.full)
    print(f"{os.path.basename(a.deck)}: {len(slides)} slides")
    if not a.full and len(lines) > a.max_lines:
        rest = len(lines) - a.max_lines
        lines = lines[:a.max_lines] + [f"... {rest} more lines (--full for all)"]
    print("\n".join(lines))


if __name__ == "__main__":
    main()
