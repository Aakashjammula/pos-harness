#!/usr/bin/env python3
"""Attach a reviewer comment (or a reply) to a passage of a .docx.

  comment.py in.docx out.docx --anchor "exact visible text" --text "Please cite this." --author "Jane Doe"
  comment.py in.docx out.docx --reply-to 0 --text "Done." --author "Bob"
  comment.py in.docx out.docx --anchor "..." --text "..." --occurrence 2

Creates word/comments.xml (and commentsExtended.xml for replies) when missing,
adds the relationship and content-type entries, and places
<w:commentRangeStart/>, <w:commentRangeEnd/> and the reference run in the body.
Prints the new comment id as JSON.
"""
import argparse
import json
import os
import random
import sys

from lxml import etree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _ooxml import (MAIN_PART, MC_NS, W14_NS, W15_NS, W_NS, Package, body_paragraphs,  # noqa: E402
                    die, find_in_paragraph, now_iso, para_text, set_text, w)

COMMENTS = "word/comments.xml"
EXTENDED = "word/commentsExtended.xml"
REL_COMMENTS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments"
REL_EXTENDED = "http://schemas.microsoft.com/office/2011/relationships/commentsExtended"
CT_COMMENTS = "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"
CT_EXTENDED = "application/vnd.openxmlformats-officedocument.wordprocessingml.commentsExtended+xml"
NSMAP = {"w": W_NS, "w14": W14_NS, "w15": W15_NS, "mc": MC_NS}


def new_root(tag):
    root = etree.Element(tag, nsmap=NSMAP)
    root.set("{%s}Ignorable" % MC_NS, "w14 w15")
    return root


def para_id():
    return "%08X" % random.randint(1, 0x7FFFFFFE)


def ensure_part(pkg, name, tag, rel_type, ctype):
    root = pkg.xml(name)
    if root is None:
        root = new_root(tag)
        pkg.set_xml(name, root)
        pkg.parts[name] = b""
    pkg.add_rel(MAIN_PART, rel_type, os.path.basename(name))
    pkg.add_override(name, ctype)
    return root


def ref_run(cid):
    r = etree.Element(w("r"))
    rpr = etree.SubElement(r, w("rPr"))
    style = etree.SubElement(rpr, w("rStyle"))
    style.set(w("val"), "CommentReference")
    etree.SubElement(r, w("commentReference")).set(w("id"), str(cid))
    return r


def marker(tag, cid):
    el = etree.Element(w(tag))
    el.set(w("id"), str(cid))
    return el


def find_anchor(doc, needle, occurrence):
    seen = 0
    for p in body_paragraphs(doc):
        n = para_text(p).count(needle)
        if seen + n > occurrence:
            return find_in_paragraph(p, needle, occurrence - seen)
        seen += n
    return None


def para_level(el):
    """Climb to the child of <w:p> containing el (markers must be paragraph children)."""
    while el.getparent() is not None and el.getparent().tag != w("p"):
        el = el.getparent()
    return el


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help=".docx file or unpacked folder")
    ap.add_argument("output", help="output .docx (or folder)")
    ap.add_argument("--text", required=True, help="comment text (blank line = new paragraph)")
    ap.add_argument("--author", required=True)
    ap.add_argument("--initials", help="default: first letters of the author name")
    ap.add_argument("--anchor", help="visible text the comment is attached to")
    ap.add_argument("--occurrence", type=int, default=0, help="which match of --anchor (0-based)")
    ap.add_argument("--reply-to", type=int, metavar="ID", help="id of the comment to reply to")
    ap.add_argument("--date", default=None, help="ISO date, default now (UTC)")
    a = ap.parse_args()
    if not a.anchor and a.reply_to is None:
        die("give --anchor TEXT (new comment) or --reply-to ID (reply)")

    pkg = Package(a.input)
    doc = pkg.xml(MAIN_PART)
    if doc is None:
        die("no %s in %s" % (MAIN_PART, a.input))
    comments = ensure_part(pkg, COMMENTS, w("comments"), REL_COMMENTS, CT_COMMENTS)
    ids = [int(c.get(w("id"))) for c in comments.findall(w("comment"))]
    cid = max(ids) + 1 if ids else 0

    # build the comment
    c = etree.SubElement(comments, w("comment"))
    c.set(w("id"), str(cid))
    c.set(w("author"), a.author)
    c.set(w("date"), a.date or now_iso())
    c.set(w("initials"), a.initials or "".join(x[0] for x in a.author.split() if x)[:3])
    last_pid = None
    for i, chunk in enumerate(a.text.split("\n\n")):
        p = etree.SubElement(c, w("p"))
        last_pid = para_id()
        p.set("{%s}paraId" % W14_NS, last_pid)
        p.set("{%s}textId" % W14_NS, "77777777")
        ppr = etree.SubElement(p, w("pPr"))
        etree.SubElement(ppr, w("pStyle")).set(w("val"), "CommentText")
        if i == 0:
            r = etree.SubElement(p, w("r"))
            rpr = etree.SubElement(r, w("rPr"))
            etree.SubElement(rpr, w("rStyle")).set(w("val"), "CommentReference")
            etree.SubElement(r, w("annotationRef"))
        r = etree.SubElement(p, w("r"))
        set_text(etree.SubElement(r, w("t")), chunk)

    if a.reply_to is not None:
        parent = comments.find("w:comment[@w:id='%d']" % a.reply_to, {"w": W_NS})
        if parent is None:
            die("no comment with id %d" % a.reply_to)
        starts = doc.findall(".//w:commentRangeStart[@w:id='%d']" % a.reply_to, {"w": W_NS})
        refs = doc.findall(".//w:commentReference[@w:id='%d']" % a.reply_to, {"w": W_NS})
        if not starts or not refs:
            die("comment %d has no markers in the body" % a.reply_to)
        starts[0].addnext(marker("commentRangeStart", cid))
        ref = para_level(refs[0])
        end = marker("commentRangeEnd", cid)
        ref.addnext(end)
        end.addnext(ref_run(cid))
        ext = ensure_part(pkg, EXTENDED, "{%s}commentsEx" % W15_NS, REL_EXTENDED, CT_EXTENDED)
        ppid = parent.findall(w("p"))[-1].get("{%s}paraId" % W14_NS)
        if ppid is None:
            ppid = para_id()
            parent.findall(w("p"))[-1].set("{%s}paraId" % W14_NS, ppid)
        if ext.find("w15:commentEx[@w15:paraId='%s']" % ppid, {"w15": W15_NS}) is None:
            pe = etree.SubElement(ext, "{%s}commentEx" % W15_NS)
            pe.set("{%s}paraId" % W15_NS, ppid)
            pe.set("{%s}done" % W15_NS, "0")
        ce = etree.SubElement(ext, "{%s}commentEx" % W15_NS)
        ce.set("{%s}paraId" % W15_NS, last_pid)
        ce.set("{%s}paraIdParent" % W15_NS, ppid)
        ce.set("{%s}done" % W15_NS, "0")
    else:
        runs = find_anchor(doc, a.anchor, a.occurrence)
        if not runs:
            die("anchor text not found: %r (run merge_runs.py first if it should exist)" % a.anchor)
        first, last = para_level(runs[0]), para_level(runs[-1])
        first.addprevious(marker("commentRangeStart", cid))
        end = marker("commentRangeEnd", cid)
        last.addnext(end)
        end.addnext(ref_run(cid))
        if pkg.xml(EXTENDED) is not None:
            ce = etree.SubElement(pkg.xml(EXTENDED), "{%s}commentEx" % W15_NS)
            ce.set("{%s}paraId" % W15_NS, last_pid)
            ce.set("{%s}done" % W15_NS, "0")

    pkg.save(a.output)
    print(json.dumps({"ok": True, "id": cid, "reply_to": a.reply_to, "output": a.output}))


if __name__ == "__main__":
    main()
