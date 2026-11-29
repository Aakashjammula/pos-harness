#!/usr/bin/env python3
"""Unpack a .docx into a folder for raw XML editing, or pack a folder back.

  pack.py unpack report.docx work/      # safe extract (skips symlinks, ../ paths)
  pack.py pack work/ report-new.docx    # [Content_Types].xml first, no extra attributes

Edit work/word/document.xml as text. Do not pretty-print it: whitespace inside
<w:t> is real document text.
"""
import argparse
import json
import os
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _ooxml import Package, die, parse_xml, write_zip  # noqa: E402


def unpack(src, dest):
    if os.path.exists(dest) and os.listdir(dest):
        die("destination %s is not empty" % dest)
    pkg = Package(src)
    os.makedirs(dest, exist_ok=True)
    pkg.save(dest)
    with zipfile.ZipFile(src) as zf:
        skipped = len([i for i in zf.infolist() if not i.is_dir()]) - len(pkg.parts)
    return {"ok": True, "folder": dest, "parts": len(pkg.parts), "skipped_unsafe": skipped}


def pack(folder, out):
    if not os.path.isdir(folder):
        die("not a folder: %s" % folder)
    pkg = Package(folder)
    bad = []
    for name, data in pkg.parts.items():
        if name.endswith((".xml", ".rels")):
            try:
                parse_xml(data)
            except Exception as e:  # noqa: BLE001
                bad.append("%s: %s" % (name, e))
    if bad:
        die("malformed XML, not packing:\n  " + "\n  ".join(bad))
    write_zip(pkg.parts, out)
    return {"ok": True, "output": out, "parts": len(pkg.parts)}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("unpack", help="extract a .docx into a folder")
    u.add_argument("docx")
    u.add_argument("folder")
    p = sub.add_parser("pack", help="zip a folder into a .docx")
    p.add_argument("folder")
    p.add_argument("docx")
    a = ap.parse_args()
    result = unpack(a.docx, a.folder) if a.cmd == "unpack" else pack(a.folder, a.docx)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
