#!/usr/bin/env python3
"""Structural edits on an existing deck or template. Slide numbers are 1-based, as shown
by inventory.py / read.py. Writes to -o OUTPUT (default: overwrite the input).

  edit_slides.py deck.pptx list
  edit_slides.py deck.pptx duplicate 3 [--after 5]          # copy slide 3 (default: right after it)
  edit_slides.py deck.pptx delete 2,4,7
  edit_slides.py deck.pptx keep 1,3,3,5                     # new order; repeats duplicate; others deleted
  edit_slides.py deck.pptx move 6 --to 2
  edit_slides.py deck.pptx hide 4      |  unhide 4
  edit_slides.py deck.pptx add --layout "Title and Content" [--after 3]
  edit_slides.py deck.pptx set-text 3 --shape "Title 1" --text "New title"
  edit_slides.py deck.pptx set-text 3 --shape 5 --bullets '["one", ["sub"], "two"]'
  edit_slides.py deck.pptx delete-shape 3 --shape 7
  edit_slides.py deck.pptx notes 3 --text "Speaker notes"

--shape takes a shape id (number) or exact name from inventory.py. set-text keeps the
formatting of the last paragraph at each level (first run). Do structure (duplicate/delete/move)
before changing text.
"""
import argparse
import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import die, is_hidden, open_pres, save_pres  # noqa: E402

R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
SHARED_HINTS = ("chart", "diagram", "oleObject", "package", "embeddings")


def slide_list(prs):
    return list(prs.slides)


def get_slide(prs, n):
    slides = slide_list(prs)
    if not 1 <= n <= len(slides):
        die(f"slide {n} out of range 1..{len(slides)}")
    return slides[n - 1]


def move_to(prs, slide, pos):
    """Move slide's sldId entry to 1-based position pos."""
    lst = prs.slides._sldIdLst
    entry = next(e for e in lst if prs.part.related_part(e.rId) is slide.part)
    lst.remove(entry)
    lst.insert(pos - 1, entry)


def duplicate(prs, n, after=None):
    src = get_slide(prs, n)
    new = prs.slides.add_slide(src.slide_layout)
    layout_rid = next(rid for rid, r in new.part.rels.items() if r.reltype.endswith("/slideLayout"))
    rid_map, warnings = {}, []
    for rid, rel in src.part.rels.items():
        if rel.reltype.endswith("/slideLayout"):
            rid_map[rid] = layout_rid
        elif rel.reltype.endswith("/notesSlide"):
            continue  # notes are per slide; don't share them
        elif rel.is_external:
            rid_map[rid] = new.part.relate_to(rel.target_ref, rel.reltype, is_external=True)
        else:
            rid_map[rid] = new.part.relate_to(rel.target_part, rel.reltype)
            if any(h in rel.reltype or h in str(rel.target_part.partname) for h in SHARED_HINTS):
                warnings.append(f"{rel.target_part.partname} is shared with the original, not copied")
    # replace the new slide's XML body with a copy of the source
    dst_el, src_el = new._element, src._element
    for child in list(dst_el):
        dst_el.remove(child)
    for child in src_el:
        dst_el.append(copy.deepcopy(child))
    for k, v in src_el.attrib.items():
        dst_el.set(k, v)
    for el in dst_el.iter():
        for attr, val in list(el.attrib.items()):
            if attr.startswith("{%s}" % R_NS) and val in rid_map:
                el.set(attr, rid_map[val])
    pos = (after if after is not None else n) + 1
    move_to(prs, new, pos)
    return pos, warnings


def delete(prs, numbers):
    slides = slide_list(prs)
    for n in numbers:
        if not 1 <= n <= len(slides):
            die(f"slide {n} out of range 1..{len(slides)}")
    lst = prs.slides._sldIdLst
    entries = list(lst)
    for n in sorted(set(numbers), reverse=True):
        e = entries[n - 1]
        rid = e.rId
        lst.remove(e)
        prs.part.drop_rel(rid)  # orphaned slide/notes parts are not written on save


def find_shape(slide, ref):
    shapes = list(slide.shapes)
    stack = list(shapes)
    while stack:
        s = stack.pop(0)
        if (str(ref).isdigit() and s.shape_id == int(ref)) or s.name == str(ref):
            return s
        if hasattr(s, "shapes"):
            stack.extend(s.shapes)
    die(f"shape {ref!r} not found; shapes: {[(s.shape_id, s.name) for s in shapes]}")


def flatten(items, level=0):
    out = []
    for it in items:
        if isinstance(it, list):
            out.extend(flatten(it, level + 1))
        else:
            out.append((str(it), level))
    return out


def set_text(shape, paras):
    """Rewrite a text frame, cloning paragraph/run formatting from existing paragraphs per level."""
    if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
        die(f"shape {shape.name!r} has no text")
    txBody = shape.text_frame._txBody
    old = txBody.findall(f"{{{A_NS}}}p")
    protos = {}
    for p in old:
        lvl = 0
        pPr = p.find(f"{{{A_NS}}}pPr")
        if pPr is not None and pPr.get("lvl"):
            lvl = int(pPr.get("lvl"))
        protos[lvl] = p  # last paragraph of each level (skips headings at the top)
    fallback = old[0] if old else None
    for p in old:
        txBody.remove(p)
    for text, lvl in paras:
        proto = protos.get(lvl)
        if proto is None:
            proto = fallback
        p = copy.deepcopy(proto) if proto is not None else txBody.makeelement(f"{{{A_NS}}}p", {})
        runs = p.findall(f"{{{A_NS}}}r")
        keep_rpr = None
        if runs and runs[0].find(f"{{{A_NS}}}rPr") is not None:
            keep_rpr = copy.deepcopy(runs[0].find(f"{{{A_NS}}}rPr"))
        for child in list(p):
            if child.tag != f"{{{A_NS}}}pPr" and child.tag != f"{{{A_NS}}}endParaRPr":
                p.remove(child)
        pPr = p.find(f"{{{A_NS}}}pPr")
        if lvl and (pPr is None or pPr.get("lvl") != str(lvl)):
            if pPr is None:
                pPr = p.makeelement(f"{{{A_NS}}}pPr", {})
                p.insert(0, pPr)
            pPr.set("lvl", str(lvl))
        r = p.makeelement(f"{{{A_NS}}}r", {})
        if keep_rpr is not None:
            r.append(keep_rpr)
        t = p.makeelement(f"{{{A_NS}}}t", {})
        t.text = text
        r.append(t)
        end = p.find(f"{{{A_NS}}}endParaRPr")
        if end is not None:
            end.addprevious(r)
        else:
            p.append(r)
        txBody.append(p)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("deck")
    ap.add_argument("action", choices=["list", "duplicate", "delete", "keep", "move", "hide", "unhide",
                                       "add", "set-text", "delete-shape", "notes"])
    ap.add_argument("slides", nargs="?", help="slide number(s), comma separated where allowed")
    ap.add_argument("--after", type=int, help="duplicate/add: put the new slide after this one (0 = first)")
    ap.add_argument("--to", type=int, help="move: new position")
    ap.add_argument("--layout", help="add: layout name or index (see inventory.py)")
    ap.add_argument("--shape", help="set-text/delete-shape: shape id or name")
    ap.add_argument("--text", help="set-text/notes: plain text (\\n = new paragraph)")
    ap.add_argument("--bullets", help="set-text: JSON list, nested list = deeper level")
    ap.add_argument("-o", "--output", help="output file (default: overwrite input)")
    a = ap.parse_args()
    prs = open_pres(a.deck)

    def nums(required=True):
        if not a.slides:
            if required:
                die(f"{a.action} needs slide number(s)")
            return []
        try:
            return [int(x) for x in a.slides.split(",") if x.strip()]
        except ValueError:
            die(f"bad slide list: {a.slides}")

    result = {}
    if a.action == "list":
        print(json.dumps([{"slide": i, "part": s.part.partname.split("/")[-1], "layout": s.slide_layout.name,
                           "hidden": is_hidden(s),
                           "title": (s.shapes.title.text_frame.text if s.shapes.title is not None else "")}
                          for i, s in enumerate(prs.slides, 1)], indent=2, ensure_ascii=False))
        return
    if a.action == "duplicate":
        n = nums()[0]
        if a.after is not None and not 0 <= a.after <= len(prs.slides):
            die(f"--after {a.after} out of range")
        pos, warns = duplicate(prs, n, a.after)
        result = {"duplicated": n, "new_position": pos, "warnings": warns}
    elif a.action == "delete":
        ns = nums()
        if len(set(ns)) >= len(prs.slides):
            die("refusing to delete every slide")
        delete(prs, ns)
        result = {"deleted": sorted(set(ns))}
    elif a.action == "keep":
        order = nums()
        total = len(prs.slides)
        for n in order:
            if not 1 <= n <= total:
                die(f"slide {n} out of range 1..{total}")
        originals = slide_list(prs)
        seen, final = set(), []
        for n in order:
            if n in seen:  # repeat -> duplicate the original slide
                pos, _ = duplicate(prs, n, len(prs.slides))
                final.append(slide_list(prs)[pos - 1])
            else:
                seen.add(n)
                final.append(originals[n - 1])
        drop = [i + 1 for i, s in enumerate(slide_list(prs)) if s not in final]
        delete(prs, drop)
        for pos, s in enumerate(final, 1):
            move_to(prs, s, pos)
        result = {"order": order, "slides": len(prs.slides)}
    elif a.action == "move":
        n = nums()[0]
        if a.to is None or not 1 <= a.to <= len(prs.slides):
            die("move needs --to N within range")
        move_to(prs, get_slide(prs, n), a.to)
        result = {"moved": n, "to": a.to}
    elif a.action in ("hide", "unhide"):
        for n in nums():
            el = get_slide(prs, n)._element
            if a.action == "hide":
                el.set("show", "0")
            elif "show" in el.attrib:
                del el.attrib["show"]
        result = {a.action: nums()}
    elif a.action == "add":
        if not a.layout:
            die("add needs --layout")
        layouts = [l for m in prs.slide_masters for l in m.slide_layouts]
        lay = next((l for l in layouts if l.name.lower() == a.layout.lower()), None)
        if lay is None and a.layout.isdigit() and int(a.layout) < len(layouts):
            lay = layouts[int(a.layout)]
        if lay is None:
            die(f"layout {a.layout!r} not found; available: {[l.name for l in layouts]}")
        s = prs.slides.add_slide(lay)
        pos = (a.after if a.after is not None else len(prs.slides) - 1) + 1
        move_to(prs, s, pos)
        result = {"added": pos, "layout": lay.name,
                  "placeholders": [{"id": p.shape_id, "name": p.name, "idx": p.placeholder_format.idx}
                                   for p in s.placeholders]}
    elif a.action == "set-text":
        if not a.shape or (a.text is None and a.bullets is None):
            die("set-text needs --shape and --text or --bullets")
        slide = get_slide(prs, nums()[0])
        shape = find_shape(slide, a.shape)
        if a.bullets is not None:
            try:
                paras = flatten(json.loads(a.bullets))
            except (json.JSONDecodeError, TypeError) as e:
                die(f"--bullets must be a JSON list: {e}")
        else:
            paras = [(line, 0) for line in a.text.replace("\\n", "\n").split("\n")]
        set_text(shape, paras)
        result = {"slide": nums()[0], "shape": shape.name, "paragraphs": len(paras)}
    elif a.action == "delete-shape":
        slide = get_slide(prs, nums()[0])
        shape = find_shape(slide, a.shape)
        shape._element.getparent().remove(shape._element)
        result = {"slide": nums()[0], "deleted_shape": shape.name}
    elif a.action == "notes":
        if a.text is None:
            die("notes needs --text")
        slide = get_slide(prs, nums()[0])
        slide.notes_slide.notes_text_frame.text = a.text.replace("\\n", "\n")
        result = {"slide": nums()[0], "notes": "set"}

    out = a.output or a.deck
    save_pres(prs, out)
    result["output"] = out
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
