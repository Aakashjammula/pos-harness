#!/usr/bin/env python3
"""Inventory a deck or template as JSON: slide size, layouts with their placeholders,
and every slide's shapes (id, name, kind, placeholder idx, box, text).
"box" is [left, top, width, height] in inches from the slide's top-left corner.

Use it to pick layouts for build_deck.py and to find the exact text to change with
replace_text.py / edit_slides.py.
"""
import argparse
import json
import re
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import die, inches, is_hidden, open_pres  # noqa: E402


def box(shape):
    """[left, top, width, height] in inches."""
    return {"box": [inches(shape.left), inches(shape.top), inches(shape.width), inches(shape.height)]}


def ph_info(shape):
    if not shape.is_placeholder:
        return None
    pf = shape.placeholder_format
    try:
        kind = pf.type.name if pf.type is not None else "OBJECT"
    except Exception:  # noqa: BLE001
        kind = str(pf.type)
    return {"idx": pf.idx, "type": kind}


def kind_of(shape):
    if getattr(shape, "has_chart", False) and shape.has_chart:
        return "chart"
    if getattr(shape, "has_table", False) and shape.has_table:
        return "table"
    st = shape.shape_type
    try:
        return st.name.lower() if st is not None else "shape"
    except Exception:  # noqa: BLE001
        return "shape"


def describe(shape, max_text):
    d = {"id": shape.shape_id, "name": shape.name, "kind": kind_of(shape)}
    ph = ph_info(shape)
    if ph:
        d["placeholder"] = ph
    d.update(box(shape))
    if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
        t = shape.text_frame.text
        if t.strip():
            d["text"] = t if len(t) <= max_text else t[:max_text] + "..."
    if d["kind"] == "group":
        d["children"] = [describe(s, max_text) for s in shape.shapes]
    return d


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("deck", help=".pptx or .potx file")
    ap.add_argument("--layouts-only", action="store_true", help="skip the per-slide shapes")
    ap.add_argument("--slides", help="only these slides, e.g. 1,3-5")
    ap.add_argument("--max-text", type=int, default=200, help="truncate text longer than this")
    a = ap.parse_args()
    if not os.path.isfile(a.deck):
        die(f"file not found: {a.deck}")
    prs = open_pres(a.deck)

    wanted = None
    if a.slides:
        wanted = set()
        try:
            for part in a.slides.split(","):
                lo, _, hi = part.partition("-")
                wanted.update(range(int(lo), int(hi or lo) + 1))
        except ValueError:
            die(f"bad --slides value: {a.slides}")

    out = {"file": a.deck,
           "slide_size_in": {"width": inches(prs.slide_width), "height": inches(prs.slide_height)},
           "layouts": [], "slides": []}
    n = 0
    for mi, master in enumerate(prs.slide_masters):
        for layout in master.slide_layouts:
            used = sum(1 for s in prs.slides if s.slide_layout == layout)
            out["layouts"].append({
                "index": n, "master": mi, "name": layout.name, "used_by_slides": used,
                "placeholders": [dict(name=p.name, **ph_info(p), **box(p)) for p in layout.placeholders],
            })
            n += 1
    if not a.layouts_only:
        for i, slide in enumerate(prs.slides, 1):
            if wanted and i not in wanted:
                continue
            notes = ""
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
                notes = slide.notes_slide.notes_text_frame.text
            out["slides"].append({
                "slide": i, "part": slide.part.partname.split("/")[-1], "hidden": is_hidden(slide),
                "layout": slide.slide_layout.name,
                "shapes": [describe(s, a.max_text) for s in slide.shapes],
                "notes": notes,
            })
    text = json.dumps(out, indent=2, ensure_ascii=False)
    # keep number lists like "box" on one line
    text = re.sub(r"\[\s+([-0-9., \n]*?)\s+\]", lambda m: "[" + re.sub(r"\s+", " ", m.group(1)) + "]", text)
    print(text)


if __name__ == "__main__":
    main()
