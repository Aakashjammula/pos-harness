#!/usr/bin/env python3
"""One entry point for PDF work. Run `pdf.py <command> -h` for a command's options.

Main:     info  text  tables  to-md  fields  fill  merge  split  rotate  create  ocr
Advanced: crop  watermark  protect  optimize  images  convert  render  layout
          check-boxes  preview-boxes  fill-flat   (see reference.md)

Content goes to the output file; the command prints one short summary line.
Pages: --pages 1-3,7,10- (1-based; 10- = to the end).
"""
import _paths  # noqa: E402  -- /file means the open folder's file
_paths.fix_argv()

import argparse
import csv
import io
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _util import die, open_reader, parse_pages, write_pdf  # noqa: E402

PRINT_LIMIT = 40


# ---------------------------------------------------------------- helpers

def stem(path):
    return os.path.splitext(os.path.basename(path))[0]


def default_out(pdf, suffix):
    """report.pdf -> ./report<suffix> (current folder, never the skill folder)."""
    return stem(pdf) + suffix


def write_text(path, text):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError as e:
        die(f"cannot write {path}: {e}")


def show(text, full):
    """Print content: all of it with --print, else at most PRINT_LIMIT lines."""
    lines = text.rstrip().splitlines()
    if full or len(lines) <= PRINT_LIMIT:
        print("\n".join(lines))
    else:
        print("\n".join(lines[:PRINT_LIMIT]))
        print(f"... ({len(lines) - PRINT_LIMIT} more lines in the file)")


def open_plumber(path, password=None):
    import pdfplumber
    if not os.path.exists(path):
        die(f"file not found: {path}")
    try:
        return pdfplumber.open(path, password=password or "")
    except Exception as e:  # noqa: BLE001
        die(f"cannot open {path}: {e}")


def ocr_page(pdf, pno, lang="eng", dpi=300, fmt="txt", password=None):
    """OCR one page (1-based). fmt 'txt' returns text, 'pdf' returns a searchable PDF path."""
    for tool in ("pdftoppm", "tesseract"):
        if not shutil.which(tool):
            die(f"'{tool}' is not installed; OCR is not possible here")
    tmp = tempfile.mkdtemp(prefix="pdfocr")
    img = os.path.join(tmp, f"p{pno}")
    cmd = ["pdftoppm", "-f", str(pno), "-l", str(pno), "-r", str(dpi), "-png", "-gray", "-singlefile"]
    if password:
        cmd += ["-upw", password]
    res = subprocess.run(cmd + [pdf, img], capture_output=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        die(f"pdftoppm failed: {res.stderr.strip()}")
    if fmt == "pdf":
        res = subprocess.run(["tesseract", img + ".png", img, "-l", lang, "pdf"], capture_output=True, encoding="utf-8", errors="replace")
        if res.returncode != 0:
            die(f"tesseract failed on page {pno}: {res.stderr.strip()}")
        with open(img + ".pdf", "rb") as f:
            data = f.read()
        shutil.rmtree(tmp, ignore_errors=True)
        return io.BytesIO(data)
    res = subprocess.run(["tesseract", img + ".png", "stdout", "-l", lang], capture_output=True, encoding="utf-8", errors="replace")
    shutil.rmtree(tmp, ignore_errors=True)
    if res.returncode != 0:
        die(f"tesseract failed on page {pno}: {res.stderr.strip()}")
    return res.stdout.strip()


def can_ocr():
    return bool(shutil.which("pdftoppm") and shutil.which("tesseract"))


def clean_cell(c):
    return "" if c is None else " ".join(str(c).split())


def md_table(rows):
    rows = [[clean_cell(c).replace("|", "\\|") for c in r] for r in rows]
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(out)


_TEXT_TABLES = {"vertical_strategy": "text", "horizontal_strategy": "text", "min_words_vertical": 2}


def _find(page, settings):
    out = []
    for t in page.find_tables(settings):
        rows = [[clean_cell(c) for c in r] for r in t.extract()]
        rows = [r for r in rows if any(r)]  # text detection adds blank rows between real ones
        if len(rows) >= 2 and max(len(r) for r in rows) >= 2:
            out.append((t.bbox, rows))
    return out


def _looks_like_a_table(rows, page_text: str = "") -> bool:
    """Text-based detection also "finds" tables in plain paragraphs. A real
    table has a steady, modest column count, mostly filled short cells, and
    cell borders between words -- prose split into columns cuts words apart."""
    widths = [len(r) for r in rows]
    common = max(set(widths), key=widths.count)
    if common < 2 or common > 15 or widths.count(common) < 0.8 * len(rows):
        return False
    if page_text:
        joined = page_text.replace("\n", " ")
        pairs = [(a, b) for r in rows for a, b in zip(r, r[1:]) if a and b]
        cut = sum(1 for a, b in pairs if a[-1].isalpha() and b[0].isalpha() and (a.split()[-1] + b.split()[0]) in joined)
        if pairs and cut > 0.1 * len(pairs):
            return False
    cells = [c for r in rows for c in r]
    filled = [c for c in cells if c]
    if len(filled) < 0.6 * len(cells):
        return False
    return sorted(len(c) for c in filled)[len(filled) // 2] <= 30


def page_tables(page, text_mode=False):
    """Tables on a pdfplumber page as [(bbox, rows)].

    Ruled tables first; when a page has none, tables without lines are found
    from the text layout and kept only if they look like real tables -- so
    one command handles both kinds, with no flag to know about.
    """
    if not text_mode:
        ruled = _find(page, {})
        if ruled:
            return ruled
    text = page.extract_text() or ""
    return [t for t in _find(page, _TEXT_TABLES) if _looks_like_a_table(t[1], text)]


# ---------------------------------------------------------------- commands

def cmd_info(a):
    r = open_reader(a.pdf, a.password)
    n = len(r.pages)
    chars, empty = 0, 0
    for p in r.pages[:50]:
        try:
            c = len((p.extract_text() or "").strip())
        except Exception:  # noqa: BLE001
            c = 0
        chars += c
        empty += c < 20
    sizes = sorted({f"{float(p.mediabox.width):.0f}x{float(p.mediabox.height):.0f}" for p in r.pages[:50]})
    try:
        nfields = len(r.get_fields() or {})
    except Exception:  # noqa: BLE001
        nfields = 0
    title = str((r.metadata or {}).get("/Title") or "").strip()
    title = "" if title.lower() == "untitled" else title
    text_state = "none (scanned: use ocr)" if chars < 20 else (
        f"{chars} chars" + (f", {empty} page(s) without text" if empty else ""))
    print(f"{a.pdf}: {n} page(s), size {', '.join(sizes)} pt, text: {text_state}, "
          f"form fields: {nfields}, encrypted: {'yes' if r.is_encrypted else 'no'}"
          + (f", title: {title[:60]}" if title else ""))


def extract_pages(a, with_tables):
    """[(page_no, markdown_or_text, n_tables, ocr_used)] for the chosen pages."""
    out = []
    with open_plumber(a.pdf, a.password) as pdf:
        idx = parse_pages(a.pages, len(pdf.pages))
        sizes = []
        for i in idx:  # body font size across the chosen pages, for headings
            sizes += [round(c["size"]) for c in pdf.pages[i].chars[:3000] if c.get("text", "").strip()]
        body = statistics.median(sizes) if sizes else 10
        for i in idx:
            page = pdf.pages[i]
            tables = page_tables(page, getattr(a, "text_mode", False)) if with_tables else []
            boxes = [b for b, _ in tables]

            def outside(obj, boxes=boxes):
                if obj.get("object_type") != "char":
                    return True
                cx, cy = (obj["x0"] + obj["x1"]) / 2, (obj["top"] + obj["bottom"]) / 2
                return not any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in boxes)

            body_page = page.filter(outside) if boxes else page
            if getattr(a, "layout", False):
                lines = [(0, t, None) for t in (body_page.extract_text(layout=True) or "").splitlines()]
            else:
                lines = [(ln["top"], ln["text"], ln) for ln in body_page.extract_text_lines(return_chars=True)]
            items = [(top, "line", (text, ln)) for top, text, ln in lines]
            items += [(b[1], "table", rows) for b, rows in tables]
            items.sort(key=lambda x: x[0])
            used_ocr = False
            if not any(t.strip() for _, kind, v in items if kind == "line" for t in [v[0]]) and not tables:
                if getattr(a, "no_ocr", False) or not can_ocr():
                    out.append((i + 1, "", 0, False))
                    continue
                print(f"page {i + 1}: no text layer, running OCR", file=sys.stderr)
                out.append((i + 1, ocr_page(a.pdf, i + 1, getattr(a, "lang", "eng"), password=a.password),
                            0, True))
                continue
            out.append((i + 1, render_items(items, body, with_tables), len(tables), used_ocr))
    return out


def render_items(items, body, markdown):
    """Lines + tables -> text. Markdown: bigger fonts become headings, gaps become paragraphs."""
    parts, prev_bottom = [], None
    for top, kind, val in items:
        if kind == "table":
            parts += ["", md_table(val), ""]
            prev_bottom = None
            continue
        text, ln = val
        if not markdown or ln is None:
            parts.append(text)
            continue
        text = text.strip()
        if not text:
            continue
        sizes = [c["size"] for c in ln["chars"] if c["text"].strip()]
        size = max(sizes) if sizes else body
        bold = sizes and all("Bold" in (c.get("fontname") or "") for c in ln["chars"] if c["text"].strip())
        gap = top - prev_bottom if prev_bottom is not None else 0
        prev_bottom = ln["bottom"]
        if text[:1] in "•▪◦●·" and len(text) > 1:
            text = "- " + text[1:].strip()
        if size >= body * 1.6:
            parts += ["", "# " + text, ""]
        elif size >= body * 1.25:
            parts += ["", "## " + text, ""]
        elif (size >= body * 1.1 or bold) and len(text) < 80:
            parts += ["", "### " + text, ""]
        elif gap > size * 0.9 or not parts or text.startswith("- "):
            parts += ["", text] if not text.startswith("- ") else [text]
        else:
            parts.append(text)
    md = "\n".join(parts)
    while "\n\n\n" in md:
        md = md.replace("\n\n\n", "\n\n")
    return md.strip()


def cmd_text(a, markdown=False):
    pages = extract_pages(a, with_tables=markdown)
    out = a.out or default_out(a.pdf, ".md" if markdown else ".txt")
    sep = "\n\n<!-- page {} -->\n\n" if markdown else "\n\n--- page {} ---\n"
    chunks = []
    for n, txt, _, _ in pages:
        chunks.append((sep.format(n) if len(pages) > 1 or not markdown else "") + txt)
    text = "".join(chunks).strip() + "\n"
    write_text(out, text)
    chars = sum(len(t) for _, t, _, _ in pages)
    ntab = sum(t for _, _, t, _ in pages)
    ocr = [str(n) for n, _, _, o in pages if o]
    blank = [str(n) for n, t, _, o in pages if not t.strip()]
    msg = f"wrote {out}: {len(pages)} page(s), {chars} chars"
    if markdown:
        msg += f", {ntab} table(s)"
    if ocr:
        msg += f", OCR used on page(s) {','.join(ocr)}"
    if blank:
        msg += f"; NO TEXT on page(s) {','.join(blank)}" + ("" if can_ocr() else " (OCR unavailable)")
    print(msg)
    if a.print:
        show(text, True)


def cmd_tables(a):
    tables = []
    with open_plumber(a.pdf, a.password) as pdf:
        for i in parse_pages(a.pages, len(pdf.pages)):
            for n, (_, rows) in enumerate(page_tables(pdf.pages[i], a.text_mode), start=1):
                tables.append({"page": i + 1, "index": n, "rows": rows})
    if not tables:
        print("no tables found (try --text-mode for tables without ruled lines; a scan needs ocr)")
        return
    out = a.out or default_out(a.pdf, "_tables.md")
    ext = os.path.splitext(out)[1].lower()
    if ext == ".json":
        write_text(out, json.dumps(tables, ensure_ascii=False, indent=1))
    elif ext == ".xlsx":
        try:
            import pandas as pd
        except ImportError:
            die("pandas is needed for .xlsx output; use .md, .csv or .json")
        with pd.ExcelWriter(out) as xw:
            for t in tables:
                head, body = t["rows"][0], t["rows"][1:]
                cols = [h or f"col{j + 1}" for j, h in enumerate(head)]
                body = [r + [""] * (len(cols) - len(r)) for r in body]
                pd.DataFrame(body, columns=cols).to_excel(
                    xw, sheet_name=f"p{t['page']}_t{t['index']}"[:31], index=False)
    elif ext == ".csv":
        paths = []
        for k, t in enumerate(tables, start=1):
            path = out if len(tables) == 1 else f"{os.path.splitext(out)[0]}_{k}.csv"
            with open(path, "w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerows(t["rows"])
            paths.append(path)
        out = ", ".join(paths) if len(paths) <= 3 else f"{paths[0]} ... {paths[-1]}"
    else:
        md = "\n\n".join(f"<!-- page {t['page']} table {t['index']} -->\n{md_table(t['rows'])}" for t in tables)
        write_text(out, md + "\n")
        if a.print:
            show(md, True)
    dims = ", ".join(f"p{t['page']}:{len(t['rows'])}x{max(len(r) for r in t['rows'])}" for t in tables[:8])
    print(f"wrote {out}: {len(tables)} table(s) ({dims}{', ...' if len(tables) > 8 else ''}; rows x cols)")


def cmd_fields(a):
    from _forms import inventory
    fields, warnings = inventory(open_reader(a.pdf, a.password))
    if not fields:
        print(f"{a.pdf}: NOT FILLABLE (no form fields). To write on a flat form see reference.md.")
        return
    lines = []
    for f in fields:
        if f["type"] == "checkbox":
            kind = "checkbox yes/no"
        elif f["type"] in ("radio", "choice"):
            kind = f"{f['type']}: " + "|".join(str(o["value"]).lstrip("/") for o in f["options"])
        else:
            kind = f["type"]
        cur = f.get("value")
        lines.append(f"p{f['page']} {f['id']} [{kind}]" + (f" = {cur}" if cur not in (None, "", "/Off") else ""))
    if a.out:
        tmpl = {f["id"]: ("no" if f["type"] == "checkbox" else str(f.get("value") or "").lstrip("/"))
                for f in fields}
        write_text(a.out, json.dumps(tmpl, indent=1, ensure_ascii=False) + "\n")
        print(f"wrote {a.out}: fill-in template for {len(fields)} field(s)")
    else:
        print(f"{a.pdf}: {len(fields)} fillable field(s)")
    show("\n".join(lines), a.print)
    for w in warnings[:5]:
        print(f"WARNING: {w}", file=sys.stderr)


def load_values(items):
    """Values from .json/.yaml files and/or key=value arguments -> [{id, value}]."""
    vals = []
    for it in items:
        low = it.lower()
        if low.endswith((".json", ".yaml", ".yml")) and os.path.exists(it):
            with open(it, encoding="utf-8") as f:
                if low.endswith(".json"):
                    try:
                        data = json.load(f)
                    except json.JSONDecodeError as e:
                        die(f"{it} is not valid JSON: {e}")
                else:
                    import yaml
                    data = yaml.safe_load(f)
            if isinstance(data, dict):
                vals += [{"id": k, "value": v} for k, v in data.items()]
            elif isinstance(data, list):
                vals += data
            else:
                die(f"{it}: expected an object of field: value")
        elif "=" in it:
            k, v = it.split("=", 1)
            vals.append({"id": k.strip(), "value": v})
        else:
            die(f"'{it}' is neither a values file (.json/.yaml) nor field=value")
    if not vals:
        die("no values given (field=value ... or values.json)")
    return vals


def cmd_fill(a):
    from _forms import fill, inventory, validate
    reader = open_reader(a.pdf, a.password)
    fields, _ = inventory(reader)
    if not fields:
        die("this PDF has no fillable fields; for flat forms see reference.md (fill-flat)")
    errors, plan = validate(fields, load_values(a.values))
    if errors:
        for e in errors[:20]:
            print(f"ERROR: {e}", file=sys.stderr)
        die(f"{len(errors)} problem(s); nothing written. List fields: pdf.py fields {a.pdf}")
    fill(reader, plan, a.out, a.need_appearances)
    after = {f["id"]: f.get("value") for f in inventory(open_reader(a.out))[0]}
    bad = [fid for fid, (f, v) in plan.items() if str(after.get(fid) or "/Off") != str(v or "/Off")]
    empty = len(fields) - sum(1 for v in after.values() if v not in (None, "", "/Off"))
    print(f"wrote {a.out}: filled {len(plan) - len(bad)}/{len(plan)} field(s), verified"
          + (f"; MISMATCH: {', '.join(bad[:5])}" if bad else "")
          + (f"; {empty} field(s) still empty" if empty else ""))


def cmd_merge(a):
    from pypdf import PdfWriter
    w, count = PdfWriter(), 0
    for item in a.inputs:
        path, rng = item, None
        if ":" in item and not os.path.exists(item):
            path, rng = item.rsplit(":", 1)
        r = open_reader(path, a.password)
        for i in parse_pages(rng, len(r.pages)):
            w.add_page(r.pages[i])
            count += 1
    write_pdf(w, a.out)
    print(f"wrote {a.out}: {count} page(s) from {len(a.inputs)} file(s)")


def cmd_split(a):
    from pypdf import PdfWriter
    r = open_reader(a.pdf, a.password)
    total = len(r.pages)
    if a.ranges:
        groups = [parse_pages(p, total) for p in a.ranges.split(",") if p.strip()]
    else:
        n = a.every or 1
        if n < 1:
            die("--every must be >= 1")
        groups = [list(range(s, min(s + n, total))) for s in range(0, total, n)]
    os.makedirs(a.outdir, exist_ok=True)
    paths = []
    for g in groups:
        w = PdfWriter()
        for i in g:
            w.add_page(r.pages[i])
        name = f"{stem(a.pdf)}_p{g[0] + 1}" + (f"-{g[-1] + 1}" if len(g) > 1 else "") + ".pdf"
        paths.append(os.path.join(a.outdir, name))
        write_pdf(w, paths[-1])
    print(f"wrote {len(paths)} file(s) to {a.outdir}/: {', '.join(os.path.basename(p) for p in paths[:6])}"
          + (" ..." if len(paths) > 6 else ""))


def cmd_rotate(a):
    from pypdf import PdfWriter
    r = open_reader(a.pdf, a.password)
    w = PdfWriter(clone_from=r)
    chosen = parse_pages(a.pages, len(r.pages))
    for i in chosen:
        w.pages[i].rotate(a.degrees)
    write_pdf(w, a.out)
    print(f"wrote {a.out}: rotated {len(chosen)} page(s) by {a.degrees} degrees")


def cmd_create(a):
    from _create import create
    pages = create(a.source, a.out, a.pagesize, a.title)
    print(f"wrote {a.out}: {pages} page(s)")


def cmd_ocr(a):
    r = open_reader(a.pdf, a.password)
    idx = parse_pages(a.pages, len(r.pages))
    out = a.out or default_out(a.pdf, ".txt")
    if out.lower().endswith(".pdf"):
        from pypdf import PdfReader, PdfWriter
        w = PdfWriter()
        for i in idx:
            w.add_page(PdfReader(ocr_page(a.pdf, i + 1, a.lang, a.dpi, "pdf", a.password)).pages[0])
        write_pdf(w, out)
        print(f"wrote {out}: searchable PDF, {len(idx)} page(s) OCRed")
        return
    parts = [(i + 1, ocr_page(a.pdf, i + 1, a.lang, a.dpi, password=a.password)) for i in idx]
    sep = "\n\n<!-- page {} -->\n\n" if out.endswith(".md") else "\n\n--- page {} ---\n"
    text = "".join((sep.format(n) if len(parts) > 1 else "") + t for n, t in parts).strip() + "\n"
    write_text(out, text)
    print(f"wrote {out}: {len(parts)} page(s) OCRed, {sum(len(t) for _, t in parts)} chars")
    if a.print:
        show(text, True)


# ---------------------------------------------------------------- CLI

def main():
    from _extra import COMMANDS as EXTRA
    if len(sys.argv) > 1 and sys.argv[1] in EXTRA:
        EXTRA[sys.argv[1]](sys.argv[2:])
        return
    ap = argparse.ArgumentParser(prog="pdf.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="command")

    def add(name, fn, help_, pdf=True, out=None, pages=False, pr=False):
        p = sub.add_parser(name, help=help_, description=help_)
        if pdf:
            p.add_argument("pdf")
        if out == "opt":
            p.add_argument("-o", "--out", help="output file (default: ./<name>.<ext>)")
        elif out == "req":
            p.add_argument("-o", "--out", required=True)
        if pages:
            p.add_argument("--pages", help="e.g. 1-3,7,10- (default all)")
        if pr:
            p.add_argument("--print", action="store_true", help="also print the whole result")
        p.add_argument("--password", help="password of an encrypted PDF")
        p.set_defaults(fn=fn)
        return p

    add("info", cmd_info, "One line: pages, size, has text?, form fields, encrypted.")
    p = add("text", lambda a: cmd_text(a, False), "Plain text to a .txt/.md file (OCRs pages with no text).",
            out="opt", pages=True, pr=True)
    p.add_argument("--layout", action="store_true", help="keep the visual column layout")
    p.add_argument("--no-ocr", action="store_true")
    p.add_argument("--lang", default="eng")
    p = add("to-md", lambda a: cmd_text(a, True),
            "Text + tables in reading order into one Markdown file (OCRs pages with no text).",
            out="opt", pages=True, pr=True)
    p.add_argument("--text-mode", action="store_true", help="find tables without ruled lines")
    p.add_argument("--no-ocr", action="store_true")
    p.add_argument("--lang", default="eng")
    p = add("tables", cmd_tables, "Tables to .md (default), .csv, .xlsx or .json.", out="opt", pages=True, pr=True)
    p.add_argument("--text-mode", action="store_true", help="find tables without ruled lines")
    p = add("fields", cmd_fields, "List fillable form fields; -o values.json writes a fill-in template.",
            pr=True)
    p.add_argument("-o", "--out", help="write a {field: value} template JSON here")
    p = add("fill", cmd_fill, "Fill a fillable form: values.json/.yaml and/or field=value pairs.", out="req")
    p.add_argument("values", nargs="+", help="values.json | values.yaml | field=value ...")
    p.add_argument("--need-appearances", action="store_true", help="ask viewers to redraw fields")
    p = add("merge", cmd_merge, "Merge PDFs; pick pages with file.pdf:1-3.", pdf=False, out="req")
    p.add_argument("inputs", nargs="+")
    p = add("split", cmd_split, "Split into one file per page, --every N, or --ranges 1-3,4-.")
    p.add_argument("-o", "--outdir", required=True)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--every", type=int)
    g.add_argument("--ranges")
    p = add("rotate", cmd_rotate, "Rotate pages clockwise.", out="req", pages=True)
    p.add_argument("--degrees", type=int, choices=[90, 180, 270, -90], default=90)
    p = add("create", cmd_create, "New PDF from a Markdown file ('-' = stdin).", pdf=False, out="req")
    p.add_argument("source")
    p.add_argument("--pagesize", choices=["A4", "letter"], default="A4")
    p.add_argument("--title")
    p = add("ocr", cmd_ocr, "OCR a scanned PDF to .txt/.md, or to a searchable .pdf.", out="opt", pages=True,
            pr=True)
    p.add_argument("--lang", default="eng", help="tesseract language(s), e.g. eng+deu")
    p.add_argument("--dpi", type=int, default=300)
    for name in EXTRA:
        sub.add_parser(name, help="advanced, see reference.md", add_help=False)

    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
