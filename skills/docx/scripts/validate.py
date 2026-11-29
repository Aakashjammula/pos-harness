#!/usr/bin/env python3
"""Check a .docx (or unpacked folder) for structural problems before delivering it.

  validate.py out.docx                               # package + XML sanity checks
  validate.py out.docx --original in.docx            # also: no untracked text changes
  validate.py out.docx --original in.docx --author "Jane"   # only Jane's revisions are new
  validate.py work/ --fix                            # repair what can be repaired, in place

Checks: XML well-formed; relationship targets exist; every part has a content
type; r:id references resolve; unique comment/bookmark ids; comment markers
match comments; xml:space="preserve" on text with edge spaces (--fix adds it);
no <w:t> inside <w:del> and no <w:delText> outside it; revisions carry
author+date; w14:paraId below 0x80000000.
With --original: undoing the new revisions must give back the original text,
otherwise some edit was made without revision marks.
Exit 0 = pass, 1 = problems found, 2 = usage error.
"""
import argparse
import difflib
import json
import os
import posixpath
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _ooxml import (CT_NS, MAIN_PART, NS, R_NS, W14_NS, XML_NS, Package, parse_xml,  # noqa: E402
                    w)

REV_TAGS = [w(t) for t in ("ins", "del", "moveFrom", "moveTo", "rPrChange", "pPrChange")]


def check_package(pkg, fix):
    errs, warns, fixed = [], [], 0
    parsed = {}
    for name, data in pkg.parts.items():
        if name.endswith((".xml", ".rels")):
            try:
                parsed[name] = parse_xml(data)
            except Exception as e:  # noqa: BLE001
                errs.append("%s: malformed XML: %s" % (name, e))
    ct = parsed.get("[Content_Types].xml")
    if ct is None:
        return ["missing [Content_Types].xml"], warns, 0, parsed
    defaults = {d.get("Extension", "").lower() for d in ct.findall("{%s}Default" % CT_NS)}
    overrides = {o.get("PartName", "").lstrip("/") for o in ct.findall("{%s}Override" % CT_NS)}
    for name in pkg.parts:
        if name == "[Content_Types].xml":
            continue
        if name not in overrides and name.rsplit(".", 1)[-1].lower() not in defaults:
            errs.append("%s: no content type (add a Default or Override)" % name)
    for o in overrides:
        if o not in pkg.parts:
            errs.append("[Content_Types].xml: Override for missing part /%s" % o)
    referenced = set()
    for name, root in parsed.items():
        if not name.endswith(".rels"):
            continue
        src_dir = posixpath.dirname(posixpath.dirname(name))
        src_part = posixpath.join(src_dir, posixpath.basename(name)[:-5])
        rel_ids = set()
        for rel in root:
            rel_ids.add(rel.get("Id"))
            if rel.get("TargetMode") == "External":
                continue
            target = rel.get("Target", "")
            full = target.lstrip("/") if target.startswith("/") else \
                posixpath.normpath(posixpath.join(src_dir, target))
            referenced.add(full)
            if full not in pkg.parts:
                errs.append("%s: relationship %s points to missing %s" % (name, rel.get("Id"), full))
        part_root = parsed.get(src_part)
        if part_root is not None:
            for el in part_root.iter():
                for k, v in el.attrib.items():
                    if k.startswith("{%s}" % R_NS) and v not in rel_ids:
                        errs.append("%s: r:%s=%r has no relationship" % (src_part, k.split("}")[1], v))
    for name in pkg.parts:
        if name.endswith(".rels") or name == "[Content_Types].xml" or name in referenced:
            continue
        warns.append("%s: not referenced by any relationship" % name)

    for name, root in parsed.items():
        if not name.startswith("word/") or name.endswith(".rels"):
            continue
        for t in root.iter(w("t"), w("delText"), w("instrText"), w("delInstrText")):
            txt = t.text or ""
            if txt != txt.strip() and t.get("{%s}space" % XML_NS) != "preserve":
                if fix:
                    t.set("{%s}space" % XML_NS, "preserve")
                    fixed += 1
                else:
                    errs.append("%s: text %r has edge spaces but no xml:space=\"preserve\"" % (name, txt[:30]))
        for t in root.iter(w("t"), w("instrText")):
            if any(a.tag == w("del") for a in t.iterancestors()):
                errs.append("%s: <w:%s> inside <w:del> (use w:delText / w:delInstrText): %r"
                            % (name, t.tag.split("}")[1], (t.text or "")[:30]))
        for t in root.iter(w("delText"), w("delInstrText")):
            if not any(a.tag in (w("del"), w("moveFrom")) for a in t.iterancestors()):
                errs.append("%s: <w:delText> outside <w:del>: %r" % (name, (t.text or "")[:30]))
        for el in root.iter(*REV_TAGS):
            if el.get(w("id")) is None or el.get(w("author")) is None:
                errs.append("%s: <w:%s> missing w:id or w:author" % (name, el.tag.split("}")[1]))
            elif el.get(w("date")) is None:
                warns.append("%s: <w:%s id=%s> has no w:date" % (name, el.tag.split("}")[1], el.get(w("id"))))
        for el in root.iter():
            pid = el.get("{%s}paraId" % W14_NS)
            if pid is not None:
                try:
                    if int(pid, 16) >= 0x80000000:
                        errs.append("%s: w14:paraId %s must be below 80000000" % (name, pid))
                except ValueError:
                    errs.append("%s: w14:paraId %r is not hex" % (name, pid))
        bm = [b.get(w("id")) for b in root.iter(w("bookmarkStart"))]
        dup = {i for i in bm if bm.count(i) > 1}
        if dup:
            errs.append("%s: duplicate bookmark ids %s" % (name, sorted(dup)))
    if fix and fixed:
        for name, root in parsed.items():
            pkg.set_xml(name, root)
    # comments
    doc = parsed.get(MAIN_PART)
    com = parsed.get("word/comments.xml")
    if doc is not None:
        cids = [c.get(w("id")) for c in com.findall(w("comment"))] if com is not None else []
        if len(cids) != len(set(cids)):
            errs.append("word/comments.xml: duplicate comment ids")
        starts = [e.get(w("id")) for e in doc.iter(w("commentRangeStart"))]
        ends = [e.get(w("id")) for e in doc.iter(w("commentRangeEnd"))]
        refs = [e.get(w("id")) for e in doc.iter(w("commentReference"))]
        if sorted(starts) != sorted(ends):
            errs.append("document.xml: commentRangeStart/End ids do not pair up")
        for i in set(starts + ends + refs):
            if i not in cids:
                errs.append("document.xml: comment marker id %s has no comment" % i)
        for i in cids:
            if i not in refs:
                warns.append("comment %s has no commentReference in the body (it will be hidden)" % i)
    return errs, warns, fixed, parsed


def view_text(root, revert):
    """Visible body text where revisions selected by revert(el) are undone."""
    out = []
    body = root.find(w("body"))
    if body is None:
        return ""

    def walk(el, buf):
        for ch in el:
            tag = ch.tag
            if tag in (w("ins"), w("moveTo")) and ch.getparent().tag != w("rPr"):
                if not revert(ch):
                    walk(ch, buf)
            elif tag in (w("del"), w("moveFrom")) and ch.getparent().tag != w("rPr"):
                if revert(ch):
                    walk(ch, buf)
            elif tag in (w("t"), w("delText")):
                buf.append(ch.text or "")
            elif tag == w("tab"):
                buf.append("\t")
            elif tag in (w("pPr"), w("rPr")):
                continue
            elif tag == w("p"):
                walk(ch, buf)
                mark = ch.find("w:pPr/w:rPr", NS)
                joined = False
                if mark is not None:
                    ins, dele = mark.find(w("ins")), mark.find(w("del"))
                    joined = (ins is not None and revert(ins)) or (dele is not None and not revert(dele))
                buf.append("" if joined else "\n")
            else:
                walk(ch, buf)
    walk(body, out)
    return "".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", help=".docx file or unpacked folder")
    ap.add_argument("--original", help="the document before your edits")
    ap.add_argument("--author", help="with --original: only this author's revisions count as new")
    ap.add_argument("--fix", action="store_true", help="repair fixable problems in place")
    ap.add_argument("-v", "--verbose", action="store_true", help="also print warnings")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        sys.exit(2 if e.code else 0)
    if a.author and not a.original:
        print("error: --author needs --original", file=sys.stderr)
        sys.exit(2)
    if not os.path.exists(a.target):
        print("error: not found: %s" % a.target, file=sys.stderr)
        sys.exit(2)

    pkg = Package(a.target)
    errs, warns, fixed, parsed = check_package(pkg, a.fix)
    info = {}
    doc = parsed.get(MAIN_PART)
    if doc is None:
        errs.append("missing %s" % MAIN_PART)
    n_rev = len(list(doc.iter(*REV_TAGS))) if doc is not None else 0
    info["revisions"] = n_rev
    if a.original and doc is not None:
        orig = Package(a.original).xml(MAIN_PART)
        info["paragraphs_delta"] = len(list(doc.iter(w("p")))) - len(list(orig.iter(w("p"))))
        if a.author:
            mine = lambda el: el.get(w("author")) == a.author  # noqa: E731
            before = view_text(orig, lambda el: False)
            after = view_text(doc, mine)
        else:
            before = view_text(orig, lambda el: True)
            after = view_text(doc, lambda el: True)
        if before != after:
            diff = list(difflib.unified_diff(before.splitlines(), after.splitlines(),
                                             "original", "edited-with-revisions-undone", lineterm="", n=0))
            errs.append("text changed outside tracked revisions (edits not wrapped in w:ins/w:del, "
                        "or a revision by another author was altered):\n" + "\n".join(diff[:40]))
        info["untracked_changes"] = before != after
    elif n_rev:
        info["note"] = "document has revisions; pass --original to verify they cover every edit"
    if a.fix and fixed:
        pkg.save()
        info["fixed"] = fixed
    result = {"ok": not errs, "errors": len(errs), "warnings": len(warns), **info}
    for e in errs:
        print("ERROR: " + e)
    if a.verbose:
        for x in warns:
            print("warn: " + x)
    print(json.dumps(result))
    sys.exit(0 if not errs else 1)


if __name__ == "__main__":
    main()
