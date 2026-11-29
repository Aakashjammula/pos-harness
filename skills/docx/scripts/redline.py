#!/usr/bin/env python3
"""Make tracked changes (revision marks) in a .docx, attributed to an author.

Each edit is one JSON object in a list (file or stdin), applied in order:
  {"replace": "old words", "with": "new words"}    # <w:del> old + <w:ins> new
  {"delete": "words to remove"}                     # <w:del>
  {"insert": " added text", "after": "anchor"}      # <w:ins> right after anchor
  {"insert": "added text", "before": "anchor"}      # <w:ins> right before anchor
  {"delete_paragraph": "text inside the paragraph"} # whole paragraph incl. its mark
  {"insert_paragraph": "New paragraph text", "after": "text in previous paragraph"}
Optional per edit: "occurrence": N (0-based, default 0), "all": true.

Usage: redline.py in.docx out.docx --author "Jane Doe" --edits edits.json
       redline.py in.docx out.docx --author "Jane" --replace "30 days" "45 days"
Text is matched on what Word shows (runs are split as needed); existing
revisions by others are never rewritten (deleting inside someone's insertion
nests a <w:del> in it, which is how Word rejects their insertion).
"""
import argparse
import copy
import json
import os
import sys

from lxml import etree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _ooxml import (MAIN_PART, W_NS, Package, body_paragraphs, die, find_in_paragraph,  # noqa: E402
                    max_id, now_iso, para_text, set_text, visible_runs, w)


class Redliner:
    def __init__(self, root, author, date):
        self.root = root
        self.author = author
        self.date = date
        self.next_id = max_id(root) + 1

    def mark(self, tag):
        el = etree.Element(w(tag))
        el.set(w("id"), str(self.next_id))
        self.next_id += 1
        el.set(w("author"), self.author)
        el.set(w("date"), self.date)
        return el

    # -- primitives --------------------------------------------------------
    def new_run(self, template, text):
        r = etree.Element(w("r"))
        rpr = template.find(w("rPr")) if template is not None else None
        if rpr is not None:
            r.append(copy.deepcopy(rpr))
        t = etree.SubElement(r, w("t"))
        set_text(t, text)
        return r

    def to_deleted(self, run):
        for t in run.iter(w("t")):
            t.tag = w("delText")
        for t in run.iter(w("instrText")):
            t.tag = w("delInstrText")

    def delete_runs(self, runs):
        """Wrap runs in <w:del>, grouping consecutive siblings. Returns last wrapper."""
        last, group = None, []
        for r in runs + [None]:
            if group and (r is None or r.getprevious() is not group[-1]):
                wrapper = self.mark("del")
                group[0].addprevious(wrapper)
                for g in group:
                    self.to_deleted(g)
                    wrapper.append(g)
                last = wrapper
                group = []
            if r is not None:
                group.append(r)
        return last

    def place_after(self, ref, el):
        """Insert el after ref; split another author's <w:ins> if ref sits inside it."""
        parent = ref.getparent()
        if parent.tag == w("ins"):
            tail = [s for s in ref.itersiblings()]
            ref_ins = parent
            if tail:
                clone = etree.Element(w("ins"), dict(ref_ins.attrib))
                clone.set(w("id"), str(self.next_id))
                self.next_id += 1
                for s in tail:
                    clone.append(s)
                ref_ins.addnext(clone)
            ref_ins.addnext(el)
        else:
            ref.addnext(el)

    def place_before(self, ref, el):
        parent = ref.getparent()
        if parent.tag == w("ins"):
            head = [s for s in ref.itersiblings(preceding=True)][::-1]
            if head:
                clone = etree.Element(w("ins"), dict(parent.attrib))
                clone.set(w("id"), str(self.next_id))
                self.next_id += 1
                for s in head:
                    clone.append(s)
                parent.addprevious(clone)
            parent.addprevious(el)
        else:
            ref.addprevious(el)

    def insert_text(self, text, ref, before=False):
        ins = self.mark("ins")
        ins.append(self.new_run(ref, text))
        (self.place_before if before else self.place_after)(ref, ins)

    # -- edits -------------------------------------------------------------
    def find(self, needle, occurrence):
        if not needle:
            raise ValueError("empty search text")
        seen = 0
        for p in body_paragraphs(self.root):
            count = para_text(p).count(needle)
            if seen + count > occurrence:
                return p, find_in_paragraph(p, needle, occurrence - seen)
            seen += count
        return None, None

    def count(self, needle):
        return sum(para_text(p).count(needle) for p in body_paragraphs(self.root))

    def apply(self, e):
        occ = int(e.get("occurrence", 0))
        if "replace" in e or "delete" in e:
            needle = e.get("replace", e.get("delete"))
            _p, runs = self.find(needle, occ)
            if not runs:
                raise ValueError("text not found: %r" % needle)
            first = runs[0]
            template = copy.deepcopy(first)
            last = self.delete_runs(runs)
            if "replace" in e and e.get("with"):
                ins = self.mark("ins")
                ins.append(self.new_run(template, e["with"]))
                self.place_after(last, ins)
        elif "insert" in e:
            anchor = e.get("after", e.get("before"))
            if anchor is None:
                raise ValueError('"insert" needs "after" or "before"')
            _p, runs = self.find(anchor, occ)
            if not runs:
                raise ValueError("anchor not found: %r" % anchor)
            if "before" in e:
                self.insert_text(e["insert"], runs[0], before=True)
            else:
                self.insert_text(e["insert"], runs[-1])
        elif "delete_paragraph" in e:
            p, runs = self.find(e["delete_paragraph"], occ)
            if p is None:
                raise ValueError("paragraph not found: %r" % e["delete_paragraph"])
            self.delete_runs([r for r in visible_runs(p)])
            self.mark_paragraph(p, "del")
        elif "insert_paragraph" in e:
            anchor = e.get("after")
            if anchor is None:
                raise ValueError('"insert_paragraph" needs "after"')
            p, runs = self.find(anchor, occ)
            if p is None:
                raise ValueError("anchor not found: %r" % anchor)
            # Word's model: the anchor paragraph gets a NEW (inserted) mark and the
            # new paragraph inherits the anchor's original mark/properties.
            new_p = etree.Element(w("p"))
            ppr = p.find(w("pPr"))
            if ppr is not None:
                new_ppr = copy.deepcopy(ppr)
                mark = new_ppr.find(w("rPr"))
                if mark is not None:
                    for rev in mark.findall(w("ins")) + mark.findall(w("del")):
                        mark.remove(rev)
                new_p.append(new_ppr)
                sect = ppr.find(w("sectPr"))
                if sect is not None:  # section break stays with the original mark
                    ppr.remove(sect)
            ins = self.mark("ins")
            ins.append(self.new_run(runs[0] if runs else None, e["insert_paragraph"]))
            new_p.append(ins)
            old_mark = p.find("w:pPr/w:rPr", {"w": W_NS})
            if old_mark is not None and (old_mark.find(w("ins")) is not None
                                         or old_mark.find(w("del")) is not None):
                self.mark_paragraph(new_p, "ins")  # anchor mark already revised
            else:
                self.mark_paragraph(p, "ins")
            p.addnext(new_p)
        else:
            raise ValueError("unknown edit: %s" % json.dumps(e))

    def mark_paragraph(self, p, kind):
        """Mark the paragraph mark itself as inserted/deleted (first child of pPr/rPr)."""
        ppr = p.find(w("pPr"))
        if ppr is None:
            ppr = etree.Element(w("pPr"))
            p.insert(0, ppr)
        rpr = ppr.find(w("rPr"))
        if rpr is None:
            rpr = etree.Element(w("rPr"))
            # rPr goes after most pPr children but before sectPr/pPrChange
            anchor = ppr.find(w("sectPr"))
            if anchor is None:
                anchor = ppr.find(w("pPrChange"))
            if anchor is not None:
                anchor.addprevious(rpr)
            else:
                ppr.append(rpr)
        rpr.insert(0, self.mark(kind))


def main():
    ap = argparse.ArgumentParser(description="Add tracked changes to a .docx.", epilog=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help=".docx file or unpacked folder")
    ap.add_argument("output", help="output .docx (or folder)")
    ap.add_argument("--author", required=True, help="name shown on the revisions")
    ap.add_argument("--date", default=None, help="ISO date, default now (UTC)")
    ap.add_argument("--edits", help="JSON file with a list of edits ('-' = stdin)")
    ap.add_argument("--replace", nargs=2, metavar=("OLD", "NEW"), action="append", default=[])
    ap.add_argument("--delete", action="append", default=[], metavar="TEXT")
    a = ap.parse_args()

    edits = []
    if a.edits:
        try:
            raw = sys.stdin.read() if a.edits == "-" else open(a.edits, encoding="utf-8").read()
            edits = json.loads(raw)
        except (OSError, json.JSONDecodeError) as e:
            die("cannot read edits: %s" % e)
        if isinstance(edits, dict):
            edits = [edits]
    edits += [{"replace": o, "with": n} for o, n in a.replace]
    edits += [{"delete": d} for d in a.delete]
    if not edits:
        die("no edits given (use --edits, --replace or --delete)")

    pkg = Package(a.input)
    root = pkg.xml(MAIN_PART)
    if root is None:
        die("no %s in %s" % (MAIN_PART, a.input))
    rl = Redliner(root, a.author, a.date or now_iso())
    done, errors = 0, []
    for i, e in enumerate(edits):
        try:
            if e.get("all"):
                needle = e.get("replace") or e.get("delete")
                if not needle:
                    raise ValueError('"all" works with replace/delete only')
                n = rl.count(needle)
                if n == 0:
                    raise ValueError("text not found: %r" % needle)
                # last match first, so earlier occurrence numbers stay valid
                for occ in range(n - 1, -1, -1):
                    single = {k: v for k, v in e.items() if k != "all"}
                    single["occurrence"] = occ
                    rl.apply(single)
                    done += 1
            else:
                rl.apply(e)
                done += 1
        except (ValueError, TypeError) as ex:
            errors.append("edit %d: %s" % (i, ex))
    if errors:
        die("; ".join(errors) + " (nothing written)")
    pkg.save(a.output)
    print(json.dumps({"ok": True, "changes": done, "author": a.author, "output": a.output}))


if __name__ == "__main__":
    main()
