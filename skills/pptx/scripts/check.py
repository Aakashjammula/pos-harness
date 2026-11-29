#!/usr/bin/env python3
"""Check a .pptx/.potx for problems before handing it over.

Package (errors): zip readable, every XML part well-formed, content types declared,
relationship targets exist, slide ids unique and in range, one layout per slide,
each notes slide owned by one slide.

Content (warnings): text likely overflowing its box (estimate from font size and box
size; confirm on a render), shapes off the slide edge, leftover placeholder text
(lorem ipsum, xxxx, TODO, "Click to add"...), empty placeholders, fonts under 10 pt,
overlapping text boxes.

  check.py deck.pptx            # human-readable report
  check.py deck.pptx --json
Output is text only (no images): one status line, then one short line per problem.
Exit 0 = no errors (warnings allowed; --strict makes warnings fail too), 1 = problems.
"""
import _paths  # noqa: E402  -- /file means the open folder's file
_paths.fix_argv()

import argparse
import json
import os
import posixpath
import re
import sys
import zipfile
from xml.etree import ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import estimate_height_in, open_pres  # noqa: E402

A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PR = "{http://schemas.openxmlformats.org/package/2006/relationships}"
CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
EMU = 914400
LEFTOVER = re.compile(r"lorem ipsum|\bx{4,}\b|\bTODO\b|\bTBD\b|click to (add|edit)|\binsert (your |a |the )?\w+ here|"
                      r"\[(your|insert|placeholder)[^\]]*\]|\{\{[^}]*\}\}|<\s*(insert|your)[^>]*>", re.I)


# ---------------------------------------------------------------- package checks
def package_checks(path):
    errs = []
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as e:
        return [f"not a readable zip: {e}"]
    names = set(z.namelist())
    if "[Content_Types].xml" not in names:
        return ["missing [Content_Types].xml"]
    trees = {}
    for n in names:
        if n.endswith(".xml") or n.endswith(".rels"):
            try:
                trees[n] = ET.fromstring(z.read(n))
            except ET.ParseError as e:
                errs.append(f"{n}: XML not well-formed ({e})")
    ct = trees.get("[Content_Types].xml")
    if ct is not None:
        defaults = {d.get("Extension", "").lower() for d in ct.iter(CT + "Default")}
        overrides = {o.get("PartName", "").lstrip("/") for o in ct.iter(CT + "Override")}
        for n in names:
            if n.endswith("/") or n == "[Content_Types].xml":
                continue
            ext = n.rsplit(".", 1)[-1].lower() if "." in n else ""
            if n not in overrides and ext not in defaults:
                errs.append(f"{n}: no content type declared")
        for o in overrides:
            if o not in names:
                errs.append(f"content type override for missing part /{o}")
    # relationships
    layout_count = {}
    notes_owner = {}
    for n, tree in trees.items():
        if not n.endswith(".rels"):
            continue
        folder = posixpath.dirname(posixpath.dirname(n))
        source = posixpath.join(folder, posixpath.basename(n)[:-5])
        ids = set()
        for rel in tree.iter(PR + "Relationship"):
            rid, tgt, typ = rel.get("Id"), rel.get("Target", ""), rel.get("Type", "")
            if rid in ids:
                errs.append(f"{n}: duplicate relationship id {rid}")
            ids.add(rid)
            if rel.get("TargetMode") == "External":
                continue
            full = posixpath.normpath(tgt.lstrip("/") if tgt.startswith("/") else posixpath.join(folder, tgt))
            if full.startswith(".."):
                errs.append(f"{n}: {rid} target escapes the package ({tgt})")
            elif full not in names:
                errs.append(f"{n}: {rid} points to missing part {full}")
            if re.match(r"ppt/slides/slide\d+\.xml$", source):
                if typ.endswith("/slideLayout"):
                    layout_count[source] = layout_count.get(source, 0) + 1
                if typ.endswith("/notesSlide"):
                    notes_owner.setdefault(full, []).append(source)
        # every r:id used in the source part must resolve
        src_tree = trees.get(source)
        if src_tree is not None:
            for el in src_tree.iter():
                for k, v in el.attrib.items():
                    if k.startswith(R) and k[len(R):] in ("id", "embed", "link", "pict", "dm", "lo", "qs", "cs") \
                            and v and v not in ids:
                        errs.append(f"{source}: uses {v} which has no relationship")
    # presentation slide list
    pres = trees.get("ppt/presentation.xml")
    pres_rels = trees.get("ppt/_rels/presentation.xml.rels")
    listed = []
    if pres is not None and pres_rels is not None:
        rel_t = {r.get("Id"): posixpath.normpath(posixpath.join("ppt", r.get("Target", "")))
                 for r in pres_rels.iter(PR + "Relationship")}
        seen = set()
        for s in pres.iter(P + "sldId"):
            sid = int(s.get("id", "0"))
            if sid in seen:
                errs.append(f"presentation.xml: duplicate slide id {sid}")
            if not 256 <= sid <= 2147483647:
                errs.append(f"presentation.xml: slide id {sid} outside 256..2147483647")
            seen.add(sid)
            listed.append(rel_t.get(s.get(R + "id")))
    for sl in listed:
        if sl and layout_count.get(sl, 0) != 1:
            errs.append(f"{sl}: has {layout_count.get(sl, 0)} slide layouts (needs exactly 1)")
    for notes, owners in notes_owner.items():
        if len(owners) > 1:
            errs.append(f"{notes}: shared by {owners} (each slide needs its own notes)")
    return errs


# ---------------------------------------------------------------- font size resolution
def _lvl_size(container, lvl):
    """sz (pt) from a lstStyle/txStyles-like container for paragraph level lvl."""
    if container is None:
        return None
    el = container.find(f"{A}lvl{lvl + 1}pPr/{A}defRPr")
    if el is not None and el.get("sz"):
        return int(el.get("sz")) / 100
    return None


def make_size_resolver(prs):
    default_style = prs.part._element.find(f"{P}defaultTextStyle")

    def resolve(shape, para):
        lvl = para.level
        for r in para.runs:
            if r.font.size:
                return r.font.size.pt
        epr = para._p.find(f"{A}endParaRPr")
        if not para.runs and epr is not None and epr.get("sz"):
            return int(epr.get("sz")) / 100
        lst = shape.text_frame._txBody.find(f"{A}lstStyle")
        s = _lvl_size(lst, lvl)
        if s:
            return s
        if shape.is_placeholder:
            try:
                layout_ph = shape.part.slide.slide_layout.placeholders.get(idx=shape.placeholder_format.idx)
            except Exception:  # noqa: BLE001
                layout_ph = None
            chain = []
            if layout_ph is not None:
                chain.append(layout_ph)
                master = shape.part.slide.slide_layout.slide_master
                for mp in master.placeholders:
                    if mp.placeholder_format.type == layout_ph.placeholder_format.type:
                        chain.append(mp)
                        break
            for ph in chain:
                s = _lvl_size(ph._element.find(f".//{A}lstStyle"), lvl)
                if s:
                    return s
            tx = shape.part.slide.slide_layout.slide_master._element.find(f"{P}txStyles")
            if tx is not None:
                t = shape.placeholder_format.type
                name = t.name if t is not None else "OBJECT"
                style = "titleStyle" if "TITLE" in name else (
                    "bodyStyle" if name in ("BODY", "OBJECT", "SUBTITLE", "VERTICAL_BODY") else "otherStyle")
                s = _lvl_size(tx.find(f"{P}{style}"), lvl)
                if s:
                    return s
        return _lvl_size(default_style, lvl) or 18.0
    return resolve


# ---------------------------------------------------------------- content checks
def iter_shapes(shapes):
    for s in shapes:
        yield s
        if s.shape_type == 6 and hasattr(s, "shapes"):  # group: children use group coords; skip bounds
            continue


def content_checks(path):
    prs = open_pres(path)
    W, H = prs.slide_width, prs.slide_height
    size_of = make_size_resolver(prs)
    warns = []
    tol = int(0.02 * EMU)
    for n, slide in enumerate(prs.slides, 1):
        text_boxes = []
        if not any((getattr(sh, "has_text_frame", False) and sh.text_frame.text.strip())
                   or sh.shape_type in (3, 13, 19) or getattr(sh, "has_table", False) or sh.shape_type == 6
                   for sh in slide.shapes):
            warns.append(f"slide {n}: empty slide")
        for sh in iter_shapes(slide.shapes):
            label = f"slide {n}: '{sh.name}'"
            if None not in (sh.left, sh.top, sh.width, sh.height):
                if sh.left < -tol or sh.top < -tol or sh.left + sh.width > W + tol or sh.top + sh.height > H + tol:
                    warns.append(f"slide {n}: '{sh.name}' is off the slide edge")
            if not getattr(sh, "has_text_frame", False) or not sh.has_text_frame:
                if getattr(sh, "has_table", False) and sh.has_table:
                    for row in sh.table.rows:
                        for c in row.cells:
                            if LEFTOVER.search(c.text):
                                warns.append(f"slide {n}: leftover placeholder text in table: {c.text[:40]!r}")
                continue
            tf = sh.text_frame
            text = tf.text
            if sh.is_placeholder and not text.strip():
                warns.append(f"slide {n}: empty placeholder '{sh.name}' (fill or delete it)")
                continue
            if not text.strip():
                continue
            found = sorted({m.group(0) for m in LEFTOVER.finditer(text)})
            if found:
                warns.append(f"slide {n}: leftover placeholder text {', '.join(repr(f) for f in found)}")
            paras = [p for p in tf.paragraphs]
            sizes = [size_of(sh, p) for p in paras]
            body_pr = tf._txBody.find(f"{A}bodyPr")
            scale = 1.0
            auto = None
            if body_pr is not None:
                na = body_pr.find(f"{A}normAutofit")
                if na is not None:
                    auto = "norm"
                    scale = int(na.get("fontScale", "100000")) / 100000
                if body_pr.find(f"{A}spAutoFit") is not None:
                    auto = "sp"
            small = [s for s, p in zip(sizes, paras) if p.text.strip() and s * scale < 10]
            if small:
                warns.append(f"slide {n}: font {min(small) * scale:.0f} pt in '{sh.name}' is too small")
            if sh.width is None or sh.height is None:
                continue
            ins = lambda k, d: int(body_pr.get(k, d)) / EMU if body_pr is not None else d / EMU  # noqa: E731
            w_in = sh.width / EMU - ins("lIns", 91440) - ins("rIns", 91440)
            h_in = sh.height / EMU - ins("tIns", 45720) - ins("bIns", 45720)
            if body_pr is not None and body_pr.get("wrap") == "none":
                w_in = 1e6
            if body_pr is not None and body_pr.get("vert") not in (None, "horz"):
                continue
            items = [(p.text, p.level, s * scale) for p, s in zip(paras, sizes)]
            need = estimate_height_in(items, w_in, 18)
            if auto == "sp":
                if sh.top + int((need + 0.1) * EMU) > H + tol:
                    warns.append(f"slide {n}: '{sh.name}' grows off the bottom of the slide")
            elif need > h_in * 1.08 and need - h_in > 0.15:
                warns.append(f"slide {n}: text overflows '{sh.name}' (~{need:.1f} in needed, {h_in:.1f} in box); "
                             "shorten or split")
            text_boxes.append(sh)
        for i, a in enumerate(text_boxes):
            for b in text_boxes[i + 1:]:
                ox = min(a.left + a.width, b.left + b.width) - max(a.left, b.left)
                oy = min(a.top + a.height, b.top + b.height) - max(a.top, b.top)
                if ox > 0.1 * EMU and oy > 0.1 * EMU:
                    warns.append(f"slide {n}: '{a.name}' overlaps '{b.name}'")
    return warns


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("deck")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true", help="warnings also fail (exit 1)")
    a = ap.parse_args()
    if not os.path.isfile(a.deck):
        print(f"error: file not found: {a.deck}", file=sys.stderr)
        sys.exit(1)
    errors = package_checks(a.deck)
    warnings = content_checks(a.deck) if not errors else []
    ok = not errors and not (a.strict and warnings)
    if a.json:
        print(json.dumps({"ok": ok, "errors": errors, "warnings": warnings}, indent=2, ensure_ascii=False))
    else:
        status = "FAIL" if errors else "ok"
        print(f"{status}: {a.deck} - {len(errors)} error{'s' * (len(errors) != 1)}, "
              f"{len(warnings)} warning{'s' * (len(warnings) != 1)}")
        for e in errors[:20]:
            print("error: " + e)
        for w in warnings[:30]:
            print("warn: " + w)
        if len(errors) > 20 or len(warnings) > 30:
            print("... more (use --json)")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
