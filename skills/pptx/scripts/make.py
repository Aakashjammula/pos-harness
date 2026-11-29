#!/usr/bin/env python3
"""Build a .pptx from a simple Markdown file in one step.

  make.py deck.md out.pptx [--template brand.pptx] [--theme 1B2A41/E4572E]

deck.md:
  # Deck title                 -> title slide (next plain line = subtitle)
  ## Slide title               -> new slide
  - bullet                     -> bullets; indent 2 spaces per level; **bold** works
  > speaker notes              -> notes for the current slide
  ![caption](chart.png)        -> image (alone = full image slide, with bullets = right half)
  ### Left / ### Right         -> two headed columns (exactly two ### in a slide)
  | a | b |                    -> table slide (first row = header)
  ---                          -> the next ## slide is a section divider (plain line = subtitle)

Picks a layout per slide, shrinks dense text (24 pt down to 14 pt), prints one line:
  ok: out.pptx - 4 slides, 0 warnings
followed by one 'warn:' line per problem (overflow, empty slide, missing image...).
Image paths are relative to deck.md. Exit 1 only if the deck could not be built.
"""
import _paths  # noqa: E402  -- /file means the open folder's file
_paths.fix_argv()

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import die, save_pres  # noqa: E402
from build_deck import Builder  # noqa: E402

BULLET = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+(.*)$")
IMAGE = re.compile(r"^!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)\s*$")


def nest(items):
    """[(text, level)] -> nested lists for Builder.flatten."""
    root = []
    stack = [root]
    for text, lvl in items:
        while len(stack) - 1 < lvl:
            new = []
            stack[-1].append(new)
            stack.append(new)
        while len(stack) - 1 > lvl:
            stack.pop()
        stack[-1].append(text)
    return root


def parse(md):
    """Return (outline dict, parse warnings)."""
    deck = {"title": None, "subtitle": [], "notes": []}
    slides = []
    cur = None
    pending_section = False
    in_comment = False
    indents = []
    for raw in md.splitlines():
        line = raw.rstrip()
        s = line.strip()
        if in_comment:
            in_comment = "-->" not in s
            continue
        if s.startswith("<!--"):
            in_comment = "-->" not in s
            continue
        if not s:
            continue
        if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", s):
            pending_section = True
            continue
        if s.startswith("## ") or s == "##":
            cur = {"title": s[2:].strip(), "items": [], "notes": [], "images": [], "rows": [],
                   "cols": [], "text": [], "section": pending_section}
            slides.append(cur)
            pending_section = False
            indents = []
            continue
        if s.startswith("# ") and not s.startswith("## "):
            if deck["title"] is None and cur is None:
                deck["title"] = s[2:].strip()
                continue
            s = "## " + s[2:]  # a later '#' line: treat as a slide title
            cur = {"title": s[3:].strip(), "items": [], "notes": [], "images": [], "rows": [],
                   "cols": [], "text": [], "section": pending_section}
            slides.append(cur)
            pending_section = False
            continue
        if s.startswith(">"):
            (cur["notes"] if cur else deck["notes"]).append(s.lstrip(">").strip())
            continue
        if cur is None:
            deck["subtitle"].append(s)
            continue
        if s.startswith("### "):
            cur["cols"].append({"heading": s[4:].strip(), "items": []})
            indents = []
            continue
        m = IMAGE.match(s)
        if m:
            cur["images"].append((m.group(1), m.group(2)))
            continue
        if s.startswith("|") and s.endswith("|") and len(s) > 1:
            cells = [c.strip() for c in s[1:-1].split("|")]
            if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                cur["rows"].append(cells)
            continue
        target = cur["cols"][-1]["items"] if cur["cols"] else cur["items"]
        m = BULLET.match(line)
        if m:
            ind = len(m.group(1).replace("\t", "    "))
            while indents and indents[-1] > ind:
                indents.pop()
            if not indents or indents[-1] < ind:
                indents.append(ind)
            target.append((m.group(2).strip(), min(len(indents) - 1, 3)))
        elif cur["section"] and not cur["items"]:
            cur["text"].append(s)
        else:
            target.append((s, 0))
            indents = []

    outline_slides = []
    warns = []
    if deck["title"] is not None:
        outline_slides.append({"type": "title", "title": deck["title"],
                               "subtitle": " ".join(deck["subtitle"]), "notes": "\n".join(deck["notes"])})
    for n, c in enumerate(slides, len(outline_slides) + 1):
        notes = "\n".join(c["notes"])
        base = {"title": c["title"], "notes": notes}
        has_body = c["items"] or c["cols"] or c["rows"] or c["images"]
        if c["section"] and not has_body:
            outline_slides.append(dict(base, type="section", subtitle=" ".join(c["text"])))
            continue
        if not has_body:
            warns.append(f"slide {n}: empty slide (no bullets/image/table; put --- before it for a section)")
            outline_slides.append(dict(base, type="section", subtitle=" ".join(c["text"])))
            continue
        items = list(c["items"])
        cols = c["cols"]
        if len(cols) == 2 and not c["rows"]:
            if items:
                warns.append(f"slide {n}: text before the ### columns was dropped")
            outline_slides.append(dict(base, type="two_column",
                                       left_heading=cols[0]["heading"], left=nest(cols[0]["items"]),
                                       right_heading=cols[1]["heading"], right=nest(cols[1]["items"])))
            continue
        for col in cols:  # 1 or 3+ headings: inline them as bold lines
            items.append(("**" + col["heading"] + "**", 0))
            items.extend(col["items"])
        if c["rows"]:
            if items or c["images"]:
                warns.append(f"slide {n}: table slide - bullets/images on it were dropped")
            outline_slides.append(dict(base, type="table", rows=c["rows"]))
            continue
        if len(c["images"]) > 1:
            warns.append(f"slide {n}: only the first image is used")
        if c["images"] and not items:
            cap, path = c["images"][0]
            outline_slides.append(dict(base, type="image", image=path, caption=cap))
        else:
            sl = dict(base, type="bullets", bullets=nest(items))
            if c["images"]:
                sl["image"] = c["images"][0][1]
            outline_slides.append(sl)
    return {"slides": outline_slides}, warns


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("deck_md", help="Markdown file ('-' for stdin)")
    ap.add_argument("output", help="output .pptx (or .potx)")
    ap.add_argument("--template", help="use this .pptx/.potx's layouts, fonts and colours")
    ap.add_argument("--theme", help="dark/accent colours, e.g. 14342B/F2A541 (no-template decks)")
    ap.add_argument("--size", choices=["16:9", "4:3"], default="16:9")
    a = ap.parse_args()
    if a.deck_md == "-":
        md, base = sys.stdin.read(), os.getcwd()
    else:
        try:
            with open(a.deck_md, encoding="utf-8") as f:
                md = f.read()
        except OSError as e:
            die(f"cannot read {a.deck_md}: {e.strerror}")
        base = os.path.dirname(os.path.abspath(a.deck_md))
    outline, warns = parse(md)
    if not outline["slides"]:
        die("no slides found: use '# Deck title' and '## Slide title' lines")
    outline["size"] = a.size
    if a.theme:
        parts = a.theme.split("/")
        outline["theme"] = {"dark": parts[0], **({"accent": parts[1]} if len(parts) > 1 else {})}
    b = Builder(outline, base, a.template)
    prs = b.build()
    save_pres(prs, a.output)
    warns += b.warnings
    try:  # text-only layout check on the result (overflow, off-slide, leftovers)
        from check import content_checks
        flagged = {w.split(":")[0] for w in warns if "overflow" in w}
        warns += [w for w in content_checks(a.output)
                  if not ("overflow" in w and w.split(":")[0] in flagged) and w not in warns]
    except SystemExit:
        pass
    warns.sort(key=lambda w: int(re.match(r"slide (\d+)", w).group(1)) if re.match(r"slide \d+", w) else 0)
    n = len(prs.slides)
    print(f"ok: {a.output} - {n} slide{'s' if n != 1 else ''}, {len(warns)} warning{'s' if len(warns) != 1 else ''}")
    for w in warns:
        print("warn: " + w)


if __name__ == "__main__":
    main()
