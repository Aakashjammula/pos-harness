"""Shared helpers for the docx skill scripts: safe package I/O, namespaces,
run splitting and text search inside WordprocessingML paragraphs.

Written for pos from the ECMA-376 (Office Open XML) specification.
"""
import copy
import datetime as _dt
import io
import os
import posixpath
import stat
import sys
import zipfile

from lxml import etree

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"
W15_NS = "http://schemas.microsoft.com/office/word/2012/wordml"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
XML_NS = "http://www.w3.org/XML/1998/namespace"
NS = {"w": W_NS, "r": R_NS, "pr": PKG_REL_NS, "ct": CT_NS, "w14": W14_NS, "w15": W15_NS}

MAIN_PART = "word/document.xml"
# Content types of the main part that python-docx refuses (templates, macro files).
DOCX_MAIN_CT = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"


def w(tag):
    return "{%s}%s" % (W_NS, tag)


def die(msg, code=1):
    print("error: " + msg, file=sys.stderr)
    sys.exit(code)


def find_soffice():
    """LibreOffice's soffice: on PATH, else where its installers put it
    (the Windows installer doesn't add it to PATH)."""
    import shutil

    for name in ("soffice", "libreoffice"):
        path = shutil.which(name)
        if path:
            return path
    cands = ["/usr/lib/libreoffice/program/soffice", "/opt/libreoffice/program/soffice",
             "/Applications/LibreOffice.app/Contents/MacOS/soffice"]
    for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        if os.environ.get(var):
            # soffice.com is the console build: it waits, and passes output through.
            cands += [os.path.join(os.environ[var], "LibreOffice", "program", exe) for exe in ("soffice.com", "soffice.exe")]
    return next((c for c in cands if os.path.isfile(c)), None)


def soffice_env(**extra):
    """The environment for a headless soffice run. `svp` (render with no
    display) exists only in Linux builds; Windows and macOS are headless as is."""
    env = dict(os.environ, **extra)
    if sys.platform.startswith("linux"):
        env["SAL_USE_VCLPLUGIN"] = "svp"
    return env


def profile_url(folder):
    """A folder as the file: URL LibreOffice's -env:UserInstallation wants
    (`file:///C:/...` on Windows, not `file://C:\\...`)."""
    from pathlib import Path

    return Path(folder).resolve().as_uri()


def now_iso():
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True,
                          remove_blank_text=False)


def parse_xml(data):
    return etree.fromstring(data, _PARSER)


def to_bytes(root):
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


class Package:
    """An OOXML package loaded from a .docx file or an unpacked folder.

    parts maps zip member name -> bytes. Symlinks and path escapes are skipped.
    """

    def __init__(self, path):
        self.path = path
        self.is_dir = os.path.isdir(path)
        self.parts = {}
        if self.is_dir:
            for base, _dirs, files in os.walk(path):
                for f in files:
                    full = os.path.join(base, f)
                    if os.path.islink(full):
                        continue
                    name = os.path.relpath(full, path).replace(os.sep, "/")
                    with open(full, "rb") as fh:
                        self.parts[name] = fh.read()
        else:
            if not os.path.isfile(path):
                die("file not found: %s" % path)
            try:
                zf = zipfile.ZipFile(path)
            except zipfile.BadZipFile:
                die("%s is not a zip/OOXML package (old binary .doc? convert it first)" % path)
            with zf:
                for info in zf.infolist():
                    if info.is_dir() or not safe_name(info):
                        continue
                    self.parts[info.filename] = zf.read(info)
        if "[Content_Types].xml" not in self.parts:
            die("%s has no [Content_Types].xml; not an OOXML package" % path)
        self._xml = {}

    def xml(self, name):
        if name not in self._xml:
            if name not in self.parts:
                return None
            self._xml[name] = parse_xml(self.parts[name])
        return self._xml[name]

    def set_xml(self, name, root):
        self._xml[name] = root

    def flush(self):
        for name, root in self._xml.items():
            self.parts[name] = to_bytes(root)

    def save(self, out=None):
        self.flush()
        out = out or self.path
        if os.path.isdir(out) or (out == self.path and self.is_dir):
            for name, data in self.parts.items():
                full = os.path.join(out, *name.split("/"))
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, "wb") as fh:
                    fh.write(data)
        else:
            write_zip(self.parts, out)

    # relationships ------------------------------------------------------
    def rels_name(self, part):
        d, f = posixpath.split(part)
        return posixpath.join(d, "_rels", f + ".rels")

    def rels(self, part):
        name = self.rels_name(part)
        root = self.xml(name)
        if root is None:
            root = etree.Element("{%s}Relationships" % PKG_REL_NS, nsmap={None: PKG_REL_NS})
            self.set_xml(name, root)
        return root

    def add_rel(self, part, rel_type, target, external=False):
        root = self.rels(part)
        for rel in root:
            if rel.get("Type") == rel_type and rel.get("Target") == target:
                return rel.get("Id")
        ids = {rel.get("Id") for rel in root}
        n = 1
        while "rId%d" % n in ids:
            n += 1
        rel = etree.SubElement(root, "{%s}Relationship" % PKG_REL_NS)
        rel.set("Id", "rId%d" % n)
        rel.set("Type", rel_type)
        rel.set("Target", target)
        if external:
            rel.set("TargetMode", "External")
        return "rId%d" % n

    def add_override(self, part, content_type):
        root = self.xml("[Content_Types].xml")
        for o in root.findall("ct:Override", NS):
            if o.get("PartName") == "/" + part:
                return
        o = etree.SubElement(root, "{%s}Override" % CT_NS)
        o.set("PartName", "/" + part)
        o.set("ContentType", content_type)


def safe_name(info):
    """True if a zip member is a regular file with a relative, non-escaping path."""
    mode = (info.external_attr >> 16) & 0xFFFF
    if stat.S_ISLNK(mode):
        return False
    name = info.filename
    if name.startswith("/") or "\\" in name or ":" in name.split("/")[0]:
        return False
    if ".." in name.split("/"):
        return False
    return True


def write_zip(parts, out):
    """Write parts to a zip, [Content_Types].xml first, fixed timestamps, atomic."""
    order = ["[Content_Types].xml"] + sorted(n for n in parts if n != "[Content_Types].xml")
    tmp = out + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in order:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, parts[name])
    os.replace(tmp, out)


def open_python_docx(path):
    """Open a .docx/.dotx/.docm with python-docx (templates get their content type patched)."""
    import docx  # noqa: imported lazily

    try:
        return docx.Document(path)
    except ValueError:
        with zipfile.ZipFile(path) as zf:
            parts = {i.filename: zf.read(i) for i in zf.infolist() if not i.is_dir() and safe_name(i)}
        ct = parse_xml(parts["[Content_Types].xml"])
        for o in ct.findall("ct:Override", NS):
            if o.get("PartName") == "/" + MAIN_PART:
                o.set("ContentType", DOCX_MAIN_CT)
        parts["[Content_Types].xml"] = to_bytes(ct)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for n, d in parts.items():
                zf.writestr(n, d)
        buf.seek(0)
        return docx.Document(buf)


# ---------------------------------------------------------------------------
# Text search inside paragraphs
# ---------------------------------------------------------------------------
# Runs we can see: direct children of the paragraph, or inside an insertion,
# hyperlink, smart tag, or simple field. Runs inside a deletion are invisible.
VISIBLE_CONTAINERS = {w("p"), w("ins"), w("hyperlink"), w("smartTag"), w("fldSimple"),
                      w("customXml"), w("sdtContent")}


def visible_runs(p):
    out = []

    def walk(el):
        for ch in el:
            if ch.tag == w("r"):
                out.append(ch)
            elif ch.tag in VISIBLE_CONTAINERS or ch.tag == w("sdt"):
                walk(ch)
    walk(p)
    return out


def run_text(r):
    parts = []
    for ch in r:
        if ch.tag == w("t"):
            parts.append(ch.text or "")
        elif ch.tag == w("tab"):
            parts.append("\t")
        elif ch.tag in (w("br"), w("cr")):
            parts.append("\n")
        elif ch.tag == w("noBreakHyphen"):
            parts.append("-")
    return "".join(parts)


def para_text(p):
    return "".join(run_text(r) for r in visible_runs(p))


def _content(r):
    return [ch for ch in r if ch.tag != w("rPr")]


def _clone_run(r, content):
    new = etree.Element(w("r"))
    for k, v in r.attrib.items():
        new.set(k, v)
    rpr = r.find(w("rPr"))
    if rpr is not None:
        new.append(copy.deepcopy(rpr))
    for c in content:
        new.append(c)
    return new


def set_text(t, text):
    t.text = text
    if text != text.strip() or "  " in text:
        t.set("{%s}space" % XML_NS, "preserve")
    elif "{%s}space" % XML_NS in t.attrib:
        del t.attrib["{%s}space" % XML_NS]


def atomize(p):
    """Split every visible run so each holds exactly one content child."""
    for r in visible_runs(p):
        content = _content(r)
        if len(content) <= 1:
            continue
        parent = r.getparent()
        idx = parent.index(r)
        parent.remove(r)
        for i, c in enumerate(content):
            parent.insert(idx + i, _clone_run(r, [c]))


def split_run_at(r, offset):
    """Split a single-w:t run at a character offset; returns (left, right)."""
    t = r.find(w("t"))
    text = t.text or ""
    if offset <= 0 or offset >= len(text):
        return None
    right = _clone_run(r, [])
    t2 = etree.SubElement(right, w("t"))
    set_text(t2, text[offset:])
    set_text(t, text[:offset])
    r.addnext(right)
    return r, right


def find_in_paragraph(p, needle, occurrence=0):
    """Return the list of runs that exactly cover the occurrence-th match of
    needle in the visible text of p (splitting runs as needed), or None."""
    text = para_text(p)
    start = -1
    for _ in range(occurrence + 1):
        start = text.find(needle, start + 1)
        if start < 0:
            return None
    end = start + len(needle)
    atomize(p)
    # split at start and end boundaries
    for boundary in (start, end):
        pos = 0
        for r in visible_runs(p):
            n = len(run_text(r))
            if pos < boundary < pos + n and r.find(w("t")) is not None:
                split_run_at(r, boundary - pos)
                break
            pos += n
    covered, pos = [], 0
    for r in visible_runs(p):
        n = len(run_text(r))
        if pos >= start and pos + n <= end and (n > 0 or start < pos < end):
            covered.append(r)
        pos += n
    return covered


def body_paragraphs(root):
    """All paragraphs in the document body (including inside tables)."""
    body = root.find(w("body"))
    return list(body.iter(w("p"))) if body is not None else []


def max_id(*roots):
    m = 0
    for root in roots:
        if root is None:
            continue
        for el in root.iter():
            v = el.get(w("id"))
            if v is not None and v.lstrip("-").isdigit():
                m = max(m, int(v))
    return m
