#!/usr/bin/env python3
"""Find-and-replace text in a deck or template, keeping the formatting of the run where
each match starts. Works across runs, in tables, groups, and (with --notes) speaker notes.

  replace_text.py deck.pptx out.pptx --set "{{client}}=Acme" --set "2025=2026"
  replace_text.py template.potx out.pptx --map values.json     # {"old": "new", ...}
  replace_text.py deck.pptx --dry-run --set "Lorem ipsum=..."  # count only, write nothing

Matching is exact and case-sensitive. Replacement text is single-line; to rewrite a whole
box with bullets use edit_slides.py set-text. Prints JSON counts per key; with --strict,
exits 1 if any key was not found.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import die, open_pres, save_pres  # noqa: E402

A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def replace_in_paragraph(p, old, new):
    """Replace all occurrences of old in paragraph element p. Returns count."""
    count = 0
    search_from = 0
    while True:
        runs = [r for r in p.iter(A + "r") if r.find(A + "t") is not None]
        texts = [r.find(A + "t").text or "" for r in runs]
        full = "".join(texts)
        i = full.find(old, search_from)
        if i < 0 or not old:
            return count
        # locate start/end runs
        pos, start, end = 0, None, None
        for k, t in enumerate(texts):
            if start is None and i < pos + len(t):
                start = (k, i - pos)
            if start is not None and i + len(old) <= pos + len(t):
                end = (k, i + len(old) - pos)
                break
            pos += len(t)
        sk, so = start
        ek, eo = end
        ts = [r.find(A + "t") for r in runs]
        if sk == ek:
            ts[sk].text = texts[sk][:so] + new + texts[sk][eo:]
        else:
            ts[sk].text = texts[sk][:so] + new
            for k in range(sk + 1, ek):
                ts[k].text = ""
            ts[ek].text = texts[ek][eo:]
            for k in range(sk + 1, ek + 1):
                if not ts[k].text:
                    runs[k].getparent().remove(runs[k])
        count += 1
        search_from = i + len(new)


def all_paragraph_elements(part_element):
    return part_element.iter(A + "p")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("deck")
    ap.add_argument("output", nargs="?", help="output file (omit with --dry-run; '-' = overwrite input)")
    ap.add_argument("--set", action="append", default=[], metavar="OLD=NEW", help="a replacement (repeatable)")
    ap.add_argument("--map", help="JSON file with {old: new}")
    ap.add_argument("--slides", help="only these slides, e.g. 2,4-6")
    ap.add_argument("--notes", action="store_true", help="also replace inside speaker notes")
    ap.add_argument("--layouts", action="store_true", help="also replace in layouts/masters (footers etc.)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--strict", action="store_true", help="exit 1 if any key is not found")
    a = ap.parse_args()

    pairs = {}
    if a.map:
        try:
            with open(a.map, encoding="utf-8") as f:
                m = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            die(f"cannot read --map: {e}")
        if not isinstance(m, dict):
            die("--map must hold a JSON object")
        pairs.update({str(k): str(v) for k, v in m.items()})
    for s in a.set:
        if "=" not in s:
            die(f"--set needs OLD=NEW, got {s!r}")
        k, v = s.split("=", 1)
        pairs[k] = v
    if not pairs:
        die("nothing to replace: give --set or --map")
    if not a.dry_run and not a.output:
        die("give an output path (or '-' to overwrite, or --dry-run)")

    prs = open_pres(a.deck)
    wanted = None
    if a.slides:
        wanted = set()
        for part in a.slides.split(","):
            lo, _, hi = part.partition("-")
            wanted.update(range(int(lo), int(hi or lo) + 1))

    roots = []
    for i, slide in enumerate(prs.slides, 1):
        if wanted and i not in wanted:
            continue
        roots.append((f"slide {i}", slide._element))
        if a.notes and slide.has_notes_slide:
            roots.append((f"notes {i}", slide.notes_slide._element))
    if a.layouts:
        for m in prs.slide_masters:
            roots.append(("master", m._element))
            for l in m.slide_layouts:
                roots.append((f"layout {l.name}", l._element))

    counts = {k: 0 for k in pairs}
    where = {k: [] for k in pairs}
    # longest keys first so "{{name_full}}" wins over "{{name}}"
    for old in sorted(pairs, key=len, reverse=True):
        for label, root in roots:
            for p in all_paragraph_elements(root):
                n = replace_in_paragraph(p, old, pairs[old]) if not a.dry_run else \
                    "".join((t.text or "") for t in p.iter(A + "t")).count(old)
                if n:
                    counts[old] += n
                    if label not in where[old]:
                        where[old].append(label)

    missing = [k for k, v in counts.items() if v == 0]
    if not a.dry_run:
        out = a.deck if a.output == "-" else a.output
        save_pres(prs, out)
    print(json.dumps({"replaced": counts, "where": where, "not_found": missing,
                      "output": None if a.dry_run else (a.deck if a.output == "-" else a.output)},
                     indent=2, ensure_ascii=False))
    if a.strict and missing:
        sys.exit(1)


if __name__ == "__main__":
    main()
