#!/usr/bin/env python3
"""Write a clean copy of a .docx with every tracked change accepted (or rejected).

  accept_changes.py in.docx clean.docx              # accept all (pure XML, default)
  accept_changes.py in.docx orig.docx --reject      # reject all instead
  accept_changes.py in.docx clean.docx --engine soffice   # let LibreOffice do it

The XML engine handles insertions, deletions, moves, deleted/inserted
paragraph marks (paragraphs are joined like Word does), deleted table rows
and formatting changes, in the body, headers, footers, notes and comments.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _ooxml import Package, die, find_soffice, profile_url, soffice_env, w  # noqa: E402

PART_RE = re.compile(r"^word/(document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml$")
PROP_CHANGES = ["rPrChange", "pPrChange", "sectPrChange", "tblPrChange", "tblGridChange",
                "trPrChange", "tcPrChange", "tblPrExChange", "numberingChange"]
RANGE_MARKS = ["moveFromRangeStart", "moveFromRangeEnd", "moveToRangeStart", "moveToRangeEnd"]


def unwrap(el):
    parent = el.getparent()
    idx = parent.index(el)
    for i, ch in enumerate(list(el)):
        parent.insert(idx + i, ch)
    parent.remove(el)


def drop(el):
    el.getparent().remove(el)


def is_mark(el):
    """True for <w:ins>/<w:del> that flag a paragraph mark, run or table row."""
    return el.getparent() is not None and el.getparent().tag in (w("rPr"), w("trPr"))


def join_paragraphs(root, flagged):
    """Join each paragraph whose mark is removed with the following paragraph."""
    for p in flagged:
        nxt = p.getnext()
        content = [c for c in p if c.tag != w("pPr")]
        if nxt is not None and nxt.tag == w("p"):
            anchor = nxt.find(w("pPr"))
            pos = 0 if anchor is None else nxt.index(anchor) + 1
            for i, c in enumerate(content):
                nxt.insert(pos + i, c)
            drop(p)
        elif not any(c.tag == w("r") for c in content):
            if p.getparent() is not None and len(p.getparent().findall(w("p"))) > 1:
                drop(p)


def process(root, accept=True):
    keep_tag, kill_tag = ("ins", "del") if accept else ("del", "ins")
    keep_move, kill_move = ("moveTo", "moveFrom") if accept else ("moveFrom", "moveTo")
    counts = {"insertions": 0, "deletions": 0, "format_changes": 0}

    # rows flagged as removed
    for mark in list(root.iter(w(kill_tag))):
        if mark.getparent().tag == w("trPr"):
            tr = mark.getparent().getparent()
            if tr.getparent() is not None:
                drop(tr)
    # paragraph marks that disappear -> join later
    flagged = []
    for mark in list(root.iter(w(kill_tag))):
        rpr = mark.getparent()
        if rpr is not None and rpr.tag == w("rPr") and rpr.getparent() is not None \
                and rpr.getparent().tag == w("pPr"):
            flagged.append(rpr.getparent().getparent())
    # content: remove killed, unwrap kept
    for el in list(root.iter(w(kill_tag), w(kill_move))):
        if el.getparent() is None:
            continue
        if is_mark(el):
            drop(el)
        else:
            counts["deletions" if accept else "insertions"] += 1
            drop(el)
    for el in list(root.iter(w(keep_tag), w(keep_move))):
        if el.getparent() is None:
            continue
        if is_mark(el):
            drop(el)
        else:
            counts["insertions" if accept else "deletions"] += 1
            if not accept:
                for t in el.iter(w("delText")):
                    t.tag = w("t")
                for t in el.iter(w("delInstrText")):
                    t.tag = w("instrText")
            unwrap(el)
    for name in PROP_CHANGES:
        for el in list(root.iter(w(name))):
            counts["format_changes"] += 1
            parent = el.getparent()
            old = el.find(w(name[:-6]))  # e.g. rPrChange holds the old <w:rPr>
            if not accept and old is not None and name in ("rPrChange", "pPrChange"):
                # restore the old properties; keep revision marks / nested rPr / sectPr
                keep = {w("ins"), w("del"), w("rPr"), w("sectPr"), w(name)}
                for c in list(parent):
                    if c.tag not in keep:
                        parent.remove(c)
                pos = len([c for c in parent if c.tag in (w("ins"), w("del"))]) \
                    if name == "rPrChange" else 0
                for i, c in enumerate(list(old)):
                    parent.insert(pos + i, c)
            drop(el)
    for name in RANGE_MARKS:
        for el in list(root.iter(w(name))):
            drop(el)
    join_paragraphs(root, [p for p in flagged if p.getparent() is not None])
    for rpr in list(root.iter(w("rPr"))):  # empty paragraph-mark rPr left behind
        if len(rpr) == 0 and not rpr.attrib and rpr.getparent().tag == w("pPr"):
            drop(rpr)
    return counts


MACRO = r'''
import os
import uno
from com.sun.star.beans import PropertyValue

def _prop(name, value):
    p = PropertyValue()
    p.Name, p.Value = name, value
    return p

def accept_all(*args):
    ctx = uno.getComponentContext()
    smgr = ctx.ServiceManager
    desktop = smgr.createInstanceWithContext("com.sun.star.frame.Desktop", ctx)
    url = uno.systemPathToFileUrl(os.environ["POS_DOCX_PATH"])
    doc = desktop.loadComponentFromURL(url, "_blank", 0, (_prop("Hidden", True),))
    disp = smgr.createInstanceWithContext("com.sun.star.frame.DispatchHelper", ctx)
    frame = doc.getCurrentController().getFrame()
    disp.executeDispatch(frame, ".uno:" + os.environ.get("POS_DOCX_ACTION", "AcceptAllTrackedChanges"), "", 0, ())
    doc.setPropertyValue("RecordChanges", False)
    doc.storeToURL(url, (_prop("FilterName", "MS Word 2007 XML"),))
    doc.close(True)
    open(os.environ["POS_DOCX_PATH"] + ".done", "w").close()
    desktop.terminate()
'''


def soffice_accept(src, out, accept, timeout):
    exe = find_soffice()
    if not exe:
        die("LibreOffice (soffice) is not installed")
    profile = tempfile.mkdtemp(prefix="lo-profile-")
    try:
        scripts = os.path.join(profile, "user", "Scripts", "python")
        os.makedirs(scripts)
        with open(os.path.join(scripts, "posdocx.py"), "w", encoding="utf-8") as fh:
            fh.write(MACRO)
        shutil.copyfile(src, out)
        env = soffice_env(POS_DOCX_PATH=os.path.abspath(out),
                          POS_DOCX_ACTION="AcceptAllTrackedChanges" if accept else "RejectAllTrackedChanges")
        cmd = [exe, "-env:UserInstallation=" + profile_url(profile), "--headless", "--norestore",
               "--nologo", "--nolockcheck",
               "vnd.sun.star.script:posdocx.py$accept_all?language=Python&location=user"]
        try:
            res = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            res = None  # soffice sometimes hangs on exit after saving
        done = os.path.exists(out + ".done")
        if done:
            os.remove(out + ".done")
        if not done:
            msg = (res.stderr if res else "timeout").strip()
            die("LibreOffice did not finish (needs its Python/UNO support). %s" % msg)
    finally:
        shutil.rmtree(profile, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help=".docx file or unpacked folder")
    ap.add_argument("output", help="output .docx (or folder)")
    ap.add_argument("--reject", action="store_true", help="reject all changes instead of accepting")
    ap.add_argument("--engine", choices=["xml", "soffice"], default="xml")
    ap.add_argument("--timeout", type=int, default=120)
    a = ap.parse_args()
    if a.engine == "soffice":
        if os.path.isdir(a.input):
            die("--engine soffice needs a .docx file, not a folder")
        soffice_accept(a.input, a.output, not a.reject, a.timeout)
        print(json.dumps({"ok": True, "engine": "soffice", "output": a.output}))
        return
    pkg = Package(a.input)
    total = {"insertions": 0, "deletions": 0, "format_changes": 0}
    for name in sorted(pkg.parts):
        if PART_RE.match(name):
            for k, v in process(pkg.xml(name), accept=not a.reject).items():
                total[k] += v
    pkg.save(a.output)
    print(json.dumps(dict(ok=True, engine="xml", mode="reject" if a.reject else "accept",
                          output=a.output, **total)))


if __name__ == "__main__":
    main()
