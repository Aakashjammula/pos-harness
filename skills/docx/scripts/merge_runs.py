#!/usr/bin/env python3
"""Merge fragmented runs in word/document.xml so phrases become searchable.

Word splits text into many <w:r> runs (spell-check marks, edit sessions).
This script, on the main body only:
  - removes <w:proofErr>, <w:lastRenderedPageBreak> and w:rsid* attributes
  - merges neighbouring runs whose <w:rPr> is byte-identical
    (never across different <w:ins>/<w:del> wrappers)
  - joins adjacent <w:t> nodes, setting xml:space="preserve" only when needed
Works on a .docx (in place, or -o OUT) or on an unpacked folder (in place).
"""
import argparse
import json
import os
import sys

from lxml import etree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _ooxml import MAIN_PART, W_NS, Package, die, set_text, w  # noqa: E402

MERGEABLE = {w("t"), w("delText"), w("tab")}


def rpr_key(r):
    rpr = r.find(w("rPr"))
    return b"" if rpr is None else etree.tostring(rpr, method="c14n")


def mergeable(r):
    return all(ch.tag == w("rPr") or ch.tag in MERGEABLE for ch in r) and \
        not any(k for k in r.attrib)


def join_text_nodes(r):
    prev = None
    for ch in list(r):
        if prev is not None and ch.tag == prev.tag and ch.tag in (w("t"), w("delText")):
            set_text(prev, (prev.text or "") + (ch.text or ""))
            r.remove(ch)
            continue
        prev = ch if ch.tag in (w("t"), w("delText")) else None


def coalesce(root):
    removed = 0
    for el in list(root.iter(w("proofErr"), w("lastRenderedPageBreak"))):
        el.getparent().remove(el)
        removed += 1
    for el in root.iter():
        for k in [k for k in el.attrib if k.startswith("{%s}rsid" % W_NS)]:
            del el.attrib[k]
    merges = 0
    parents = {r.getparent() for r in root.iter(w("r"))}
    for parent in parents:
        children = list(parent)
        i = 0
        while i < len(children) - 1:
            a, b = children[i], children[i + 1]
            if (a.tag == w("r") and b.tag == w("r") and mergeable(a) and mergeable(b)
                    and rpr_key(a) == rpr_key(b) and (a.tail or "").strip() == ""):
                for ch in list(b):
                    if ch.tag != w("rPr"):
                        a.append(ch)
                parent.remove(b)
                children.pop(i + 1)
                merges += 1
            else:
                i += 1
    for r in root.iter(w("r")):
        join_text_nodes(r)
    return merges, removed


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", help=".docx/.dotx file or unpacked folder")
    ap.add_argument("-o", "--output", help="write to this .docx instead of in place")
    a = ap.parse_args()
    pkg = Package(a.target)
    root = pkg.xml(MAIN_PART)
    if root is None:
        die("no %s in %s" % (MAIN_PART, a.target))
    merges, removed = coalesce(root)
    pkg.save(a.output)
    print(json.dumps({"ok": True, "merged_runs": merges, "removed_markers": removed,
                      "output": a.output or a.target}))


if __name__ == "__main__":
    main()
