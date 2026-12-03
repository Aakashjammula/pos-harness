"""Less common commands for pdf.py (page ops, security, images, flat-form overlay)."""
import argparse
import glob
import io
import os
import shutil
import struct
import subprocess
import sys
import tempfile

from _util import die, dump_json, find_soffice, load_json, open_reader, parse_pages, write_pdf  # noqa: F401


# ---- _boxes ----


def load_fields(path):
    data = load_json(path)
    if not isinstance(data, dict) or "fields" not in data or "pages" not in data:
        die('fields file must look like {"pages": [...], "fields": [...]}')
    pages = {}
    for p in data["pages"]:
        if "page" not in p:
            die(f"page entry without 'page': {p}")
        if "pdf_width" in p and "pdf_height" in p:
            pages[int(p["page"])] = ("pdf", float(p["pdf_width"]), float(p["pdf_height"]))
        elif "image_width" in p and "image_height" in p:
            pages[int(p["page"])] = ("image", float(p["image_width"]), float(p["image_height"]))
        else:
            die(f"page {p['page']}: give pdf_width+pdf_height OR image_width+image_height")
    for n, f in enumerate(data["fields"]):
        if int(f.get("page", 0)) not in pages:
            die(f"field #{n + 1} ({f.get('label', '?')}): its page is not declared in 'pages'")
        box = f.get("entry_box")
        if not (isinstance(box, list) and len(box) == 4):
            die(f"field #{n + 1} ({f.get('label', '?')}): entry_box must be [x0, top, x1, bottom]")
    return pages, data["fields"]


def to_pdf_box(box, decl, page_w, page_h):
    """Convert a top-left [x0, top, x1, bottom] box (points or pixels) to PDF native
    bottom-left (x0, y0, x1, y1)."""
    _, dw, dh = decl  # for "pdf" pages the declared size equals the page, so scale is 1
    sx, sy = page_w / dw, page_h / dh
    x0, top, x1, bottom = box
    return x0 * sx, page_h - bottom * sy, x1 * sx, page_h - top * sy



# ---- crop ----
CROP_DOC = 'Crop pages by trimming margins (in points, 72 pt = 1 inch) from each edge.'
def crop_main(argv=None):
    ap = argparse.ArgumentParser(prog="pdf.py crop", description=CROP_DOC)
    ap.add_argument("pdf")
    ap.add_argument("-o", "--out", required=True)
    for side in ("left", "right", "top", "bottom"):
        ap.add_argument(f"--{side}", type=float, default=0, help=f"points to trim from the {side}")
    ap.add_argument("--pages", help="pages to crop (default all)")
    a = ap.parse_args(argv)

    from pypdf import PdfWriter
    r = open_reader(a.pdf)
    w = PdfWriter(clone_from=r)
    for i in parse_pages(a.pages, len(r.pages)):
        p = w.pages[i]
        box = p.mediabox
        x0, y0 = float(box.left) + a.left, float(box.bottom) + a.bottom
        x1, y1 = float(box.right) - a.right, float(box.top) - a.top
        if x1 <= x0 or y1 <= y0:
            die(f"page {i + 1}: margins larger than the page")
        p.mediabox.lower_left = (x0, y0)
        p.mediabox.upper_right = (x1, y1)
        p.cropbox.lower_left = (x0, y0)
        p.cropbox.upper_right = (x1, y1)
    write_pdf(w, a.out)
    print(f"wrote {a.out}")



# ---- watermark ----
WATERMARK_DOC = 'Stamp a watermark on every page: either diagonal --text, or the first page of a --stamp PDF.'
def text_stamp(text, w, h, size, opacity):
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(w, h))
    c.setFillColorRGB(0.5, 0.5, 0.5, alpha=opacity)
    c.setFont("Helvetica-Bold", size)
    c.translate(w / 2, h / 2)
    c.rotate(45)
    c.drawCentredString(0, -size / 3, text)
    c.save()
    buf.seek(0)
    from pypdf import PdfReader
    return PdfReader(buf).pages[0]


def watermark_main(argv=None):
    ap = argparse.ArgumentParser(prog="pdf.py watermark", description=WATERMARK_DOC)
    ap.add_argument("pdf")
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--text", help="watermark text, e.g. DRAFT")
    ap.add_argument("--stamp", help="PDF whose first page is laid over each page")
    ap.add_argument("--size", type=float, default=60, help="font size for --text")
    ap.add_argument("--opacity", type=float, default=0.25)
    ap.add_argument("--under", action="store_true", help="put the stamp under the page content")
    ap.add_argument("--pages", help="pages to stamp (default all)")
    a = ap.parse_args(argv)
    if not a.text and not a.stamp:
        die("give --text or --stamp")

    from pypdf import PdfWriter
    r = open_reader(a.pdf)
    w = PdfWriter(clone_from=r)
    stamp_page = open_reader(a.stamp).pages[0] if a.stamp else None
    chosen = parse_pages(a.pages, len(r.pages))
    for i in chosen:
        p = w.pages[i]
        st = stamp_page or text_stamp(a.text, float(p.mediabox.width), float(p.mediabox.height),
                                      a.size, a.opacity)
        p.merge_page(st, over=not a.under)
    write_pdf(w, a.out)
    print(f"wrote {a.out}: stamped {len(chosen)} page(s)")



# ---- protect ----
PROTECT_DOC = 'Lock a PDF with a password (AES-256) or unlock one you know the password for.'
def protect_main(argv=None):
    ap = argparse.ArgumentParser(prog="pdf.py protect", description=PROTECT_DOC)
    ap.add_argument("action", choices=["lock", "unlock", "status"])
    ap.add_argument("pdf")
    ap.add_argument("-o", "--out", help="output PDF (lock/unlock)")
    ap.add_argument("--password", help="user password (needed to open); for unlock: the password")
    ap.add_argument("--owner-password", help="owner password (full rights); default = random")
    ap.add_argument("--no-print", action="store_true", help="lock: forbid printing")
    ap.add_argument("--no-modify", action="store_true", help="lock: forbid editing and copying")
    a = ap.parse_args(argv)

    from pypdf import PdfReader, PdfWriter
    from pypdf.constants import UserAccessPermissions as P
    try:
        r = PdfReader(a.pdf)
    except Exception as e:  # noqa: BLE001
        die(f"cannot open {a.pdf}: {e}")

    if a.action == "status":
        print(f"encrypted: {r.is_encrypted}")
        return
    if not a.out:
        die("--out is required")
    if a.action == "unlock":
        if not r.is_encrypted:
            die("file is not encrypted")
        if not r.decrypt(a.password or ""):
            die("wrong password")
        w = PdfWriter(clone_from=r)
        write_pdf(w, a.out)
        print(f"wrote unlocked {a.out}")
        return
    if r.is_encrypted:
        die("file is already encrypted; unlock it first")
    if a.password is None:
        die("lock needs --password (use '' to allow opening without one but keep restrictions)")
    perms = P.PRINT | P.MODIFY | P.EXTRACT | P.ADD_OR_MODIFY | P.FILL_FORM_FIELDS \
        | P.EXTRACT_TEXT_AND_GRAPHICS | P.ASSEMBLE_DOC | P.PRINT_TO_REPRESENTATION
    if a.no_print:
        perms &= ~(P.PRINT | P.PRINT_TO_REPRESENTATION)
    if a.no_modify:
        perms &= ~(P.MODIFY | P.ADD_OR_MODIFY | P.EXTRACT | P.EXTRACT_TEXT_AND_GRAPHICS | P.ASSEMBLE_DOC)
    w = PdfWriter(clone_from=r)
    owner = a.owner_password or os.urandom(16).hex()
    w.encrypt(user_password=a.password, owner_password=owner, algorithm="AES-256", permissions_flag=perms)
    write_pdf(w, a.out)
    print(f"wrote locked {a.out}" + ("" if a.owner_password else f" (owner password: {owner})"))



# ---- optimize ----
OPTIMIZE_DOC = 'Rewrite a PDF to shrink and repair it: recompress streams, merge duplicate objects, drop unused ones.'
def optimize_main(argv=None):
    ap = argparse.ArgumentParser(prog="pdf.py optimize", description=OPTIMIZE_DOC)
    ap.add_argument("pdf")
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--image-quality", type=int, help="re-encode JPEG images at this quality (1-95), smaller files")
    ap.add_argument("--password")
    a = ap.parse_args(argv)

    from pypdf import PdfReader, PdfWriter
    try:
        r = PdfReader(a.pdf, strict=False)  # lenient parser: repairs many broken files
    except Exception as e:  # noqa: BLE001
        die(f"cannot parse {a.pdf}: {e}")
    if r.is_encrypted and not r.decrypt(a.password or ""):
        die("encrypted: pass --password")
    w = PdfWriter(clone_from=r)
    for p in w.pages:
        try:
            p.compress_content_streams()
        except Exception as e:  # noqa: BLE001
            print(f"warning: could not compress a page: {e}", file=sys.stderr)
        if a.image_quality:
            for img in p.images:
                try:
                    img.replace(img.image, quality=a.image_quality)
                except Exception as e:  # noqa: BLE001
                    print(f"warning: image {img.name} skipped: {e}", file=sys.stderr)
    w.compress_identical_objects()  # merges duplicates, drops unreferenced objects
    write_pdf(w, a.out)
    before, after = os.path.getsize(a.pdf), os.path.getsize(a.out)
    print(f"wrote {a.out}: {before} -> {after} bytes ({100 * after / max(before, 1):.0f}%)")
    if after >= before:
        print("NOTE: output is not smaller; keep the original (try without --image-quality)")



# ---- images ----
IMAGES_DOC = 'Save the images embedded in a PDF (photos, logos) into a folder. Use `pdf.py render` for whole pages.'
def images_main(argv=None):
    ap = argparse.ArgumentParser(prog="pdf.py images", description=IMAGES_DOC)
    ap.add_argument("pdf")
    ap.add_argument("-o", "--outdir", required=True)
    ap.add_argument("--pages", help="pages (default all)")
    ap.add_argument("--password")
    a = ap.parse_args(argv)

    r = open_reader(a.pdf, a.password)
    os.makedirs(a.outdir, exist_ok=True)
    n = 0
    for i in parse_pages(a.pages, len(r.pages)):
        try:
            imgs = list(r.pages[i].images)
        except Exception as e:  # noqa: BLE001
            print(f"warning: page {i + 1}: {e}", file=sys.stderr)
            continue
        for k, img in enumerate(imgs):
            ext = os.path.splitext(img.name)[1] or ".png"
            path = os.path.join(a.outdir, f"page{i + 1}_img{k + 1}{ext}")
            with open(path, "wb") as f:
                f.write(img.data)
            n += 1
            print(f"wrote {path}")
    print(f"{n} image(s) saved" if n else "no embedded images found")



# ---- convert ----
CONVERT_DOC = 'Convert office files (docx, xlsx, pptx, odt, html, ...) to PDF with LibreOffice (soffice).'
def convert_main(argv=None):
    ap = argparse.ArgumentParser(prog="pdf.py convert", description=CONVERT_DOC)
    ap.add_argument("inputs", nargs="+")
    ap.add_argument("-o", "--outdir", default=".", help="output folder (default: current)")
    a = ap.parse_args(argv)
    soffice = find_soffice()
    if not soffice:
        die("LibreOffice (soffice) is not installed")
    for f in a.inputs:
        if not os.path.exists(f):
            die(f"file not found: {f}")
    os.makedirs(a.outdir, exist_ok=True)
    try:
        res = subprocess.run([soffice, "--headless", "--convert-to", "pdf", "--outdir", a.outdir, *a.inputs],
                             capture_output=True, encoding="utf-8", errors="replace", timeout=300)
    except subprocess.TimeoutExpired:
        die("soffice timed out (close other LibreOffice windows and retry)")
    bad = []
    for f in a.inputs:
        out = os.path.join(a.outdir, os.path.splitext(os.path.basename(f))[0] + ".pdf")
        if os.path.exists(out):
            print(f"wrote {out}")
        else:
            bad.append(f)
    if bad:
        die(f"conversion failed for {bad}: {res.stderr.strip() or res.stdout.strip()}")



# ---- render ----
RENDER_DOC = "Render PDF pages to PNG/JPEG with pdftoppm. Prints each image's pixel size (use it for image coordinates)."
def image_size(path):
    """Read width/height from a PNG or JPEG header (stdlib only)."""
    with open(path, "rb") as f:
        head = f.read(24)
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", head[16:24])
        f.seek(2)
        while True:
            marker = f.read(2)
            if len(marker) < 2 or marker[0] != 0xFF:
                return None
            seg_len = struct.unpack(">H", f.read(2))[0]
            if marker[1] in (0xC0, 0xC1, 0xC2):
                f.read(1)
                h, w = struct.unpack(">HH", f.read(4))
                return w, h
            f.seek(seg_len - 2, 1)


def render_main(argv=None):
    ap = argparse.ArgumentParser(prog="pdf.py render", description=RENDER_DOC)
    ap.add_argument("pdf")
    ap.add_argument("-o", "--outdir", required=True)
    ap.add_argument("--pages", help="pages (default all)")
    ap.add_argument("--dpi", type=int, default=200)
    ap.add_argument("--max-side", type=int, default=1000,
                    help="shrink so the longest side is at most this many pixels (0 = no limit)")
    ap.add_argument("--jpeg", action="store_true", help="write JPEG instead of PNG")
    ap.add_argument("--password")
    a = ap.parse_args(argv)
    if not shutil.which("pdftoppm"):
        die("pdftoppm (poppler-utils) is not installed")

    r = open_reader(a.pdf, a.password)
    os.makedirs(a.outdir, exist_ok=True)
    ext = "jpg" if a.jpeg else "png"
    for i in parse_pages(a.pages, len(r.pages)):
        prefix = os.path.join(a.outdir, f"page{i + 1}")
        cmd = ["pdftoppm", "-f", str(i + 1), "-l", str(i + 1), "-r", str(a.dpi),
               "-jpeg" if a.jpeg else "-png", "-singlefile"]
        if a.max_side:
            cmd += ["-scale-to", str(a.max_side)]
        if a.password:
            cmd += ["-upw", a.password]
        res = subprocess.run(cmd + [a.pdf, prefix], capture_output=True, encoding="utf-8", errors="replace")
        if res.returncode != 0:
            die(f"pdftoppm failed on page {i + 1}: {res.stderr.strip()}")
        path = f"{prefix}.{ext}"
        if not os.path.exists(path):
            found = glob.glob(prefix + "*")
            die(f"expected {path}, found {found}")
        size = image_size(path)
        p = r.pages[i].mediabox
        print(f"page {i + 1}: {path} {size[0]}x{size[1]} px "
              f"(page is {float(p.width):.0f}x{float(p.height):.0f} pt)")



# ---- layout ----
LAYOUT_DOC = 'Map the layout of a flat (non-fillable) form: words, label lines, long horizontal rules,\nsmall square boxes (likely checkboxes) and row bands. All boxes are [x0, top, x1, bottom]\nin PDF points with the origin at the TOP-left (same as pdfplumber).'
def r1(v):
    return round(float(v), 1)


def group_labels(words, gap=6, tol=3):
    """Join words that sit on the same line and are close together into labels."""
    labels = []
    for w in sorted(words, key=lambda w: (round(w["top"] / tol), w["x0"])):
        last = labels[-1] if labels else None
        if last and abs(last["top"] - w["top"]) <= tol and 0 <= w["x0"] - last["x1"] <= gap:
            last["text"] += " " + w["text"]
            last["x1"] = max(last["x1"], w["x1"])
            last["bottom"] = max(last["bottom"], w["bottom"])
        else:
            labels.append({"text": w["text"], "x0": w["x0"], "top": w["top"],
                           "x1": w["x1"], "bottom": w["bottom"]})
    return [{"text": l["text"], "box": [r1(l["x0"]), r1(l["top"]), r1(l["x1"]), r1(l["bottom"])]}
            for l in labels]


def layout_main(argv=None):
    ap = argparse.ArgumentParser(prog="pdf.py layout", description=LAYOUT_DOC)
    ap.add_argument("pdf")
    ap.add_argument("-o", "--out", required=True, help="output JSON")
    ap.add_argument("--pages", help="pages (default all)")
    a = ap.parse_args(argv)

    import pdfplumber
    result = {"coordinates": "PDF points, origin top-left: [x0, top, x1, bottom]", "pages": []}
    try:
        pdf = pdfplumber.open(a.pdf)
    except Exception as e:  # noqa: BLE001
        die(f"cannot open {a.pdf}: {e}")
    with pdf:
        for i in parse_pages(a.pages, len(pdf.pages)):
            p = pdf.pages[i]
            W, H = float(p.width), float(p.height)
            words = p.extract_words(keep_blank_chars=False, use_text_flow=False)
            # horizontal rules: lines, or very flat rectangles, wider than half the page
            rules = []
            for ln in list(p.lines) + [r for r in p.rects if r["height"] <= 2]:
                if abs(ln["top"] - ln["bottom"]) <= 2 and (ln["x1"] - ln["x0"]) > W / 2:
                    rules.append([r1(ln["x0"]), r1(ln["top"]), r1(ln["x1"]), r1(ln["bottom"])])
            rules.sort(key=lambda b: b[1])
            boxes = []
            for r in p.rects:
                w_, h_ = r["width"], r["height"]
                if 5 <= w_ <= 20 and 5 <= h_ <= 20 and abs(w_ - h_) <= 2:
                    boxes.append({"box": [r1(r["x0"]), r1(r["top"]), r1(r["x1"]), r1(r["bottom"])],
                                  "center": [r1((r["x0"] + r["x1"]) / 2), r1((r["top"] + r["bottom"]) / 2)]})
            bands = [{"top": rules[k][1], "bottom": rules[k + 1][1]}
                     for k in range(len(rules) - 1) if rules[k + 1][1] - rules[k][1] > 4]
            result["pages"].append({
                "page": i + 1, "pdf_width": r1(W), "pdf_height": r1(H),
                "labels": group_labels(words),
                "words": [{"text": w["text"], "box": [r1(w["x0"]), r1(w["top"]), r1(w["x1"]), r1(w["bottom"])]}
                          for w in words],
                "rules": rules, "checkboxes": boxes, "row_bands": bands,
            })
            print(f"page {i + 1}: {len(words)} words, {len(rules)} rules, "
                  f"{len(boxes)} checkboxes, {len(bands)} row bands")
    dump_json(result, a.out)
    if not any(pg["words"] for pg in result["pages"]):
        print("NOTE: no text found - image-only form. Render it (pdf.py render) and estimate boxes "
              "in image pixels instead.")
    print(f"wrote {a.out}")



# ---- check-boxes ----
CHECK_BOXES_DOC = 'Check a flat-form fields file before filling: overlapping boxes and entry boxes too short for the font.'
DEFAULT_SIZE = 10


def overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def check_boxes_main(argv=None):
    ap = argparse.ArgumentParser(prog="pdf.py check-boxes", description=CHECK_BOXES_DOC)
    ap.add_argument("fields", help="fields JSON")
    ap.add_argument("--max", type=int, default=20, help="stop after this many problems")
    ap.add_argument("--pdf", help="the form PDF; lets image-pixel boxes be height-checked in points")
    a = ap.parse_args(argv)
    page_sizes = {}
    if a.pdf:
        from _util import open_reader
        for n, pg in enumerate(open_reader(a.pdf).pages, start=1):
            page_sizes[n] = float(pg.mediabox.height)

    pages, fields = load_fields(a.fields)
    problems = []
    boxes = []
    for f in fields:
        name = f.get("label") or f.get("text") or "?"
        boxes.append((int(f["page"]), f"entry of '{name}'", f["entry_box"]))
        if f.get("label_box"):
            boxes.append((int(f["page"]), f"label of '{name}'", f["label_box"]))
        kind, dw, dh = pages[int(f["page"])]
        b = f["entry_box"]
        height = b[3] - b[1]
        if kind == "image":
            ph = page_sizes.get(int(f["page"]))
            height = height * ph / dh if ph else None  # pixels -> points
        size = float(f.get("font_size", DEFAULT_SIZE))
        if b[2] <= b[0] or b[3] <= b[1]:
            problems.append(f"page {f['page']}: entry of '{name}' has x1<=x0 or bottom<=top: {b}")
        elif height is not None and height < size:
            problems.append(f"page {f['page']}: entry of '{name}' is {height:.1f}pt tall, "
                            f"less than font size {size}")
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            if boxes[i][0] == boxes[j][0] and overlap(boxes[i][2], boxes[j][2]):
                problems.append(f"page {boxes[i][0]}: {boxes[i][1]} overlaps {boxes[j][1]}")
            if len(problems) >= a.max:
                break
        if len(problems) >= a.max:
            break
    if problems:
        for p in problems[:a.max]:
            print(f"PROBLEM: {p}")
        if len(problems) >= a.max:
            print(f"(stopped after {a.max})")
        sys.exit(1)
    print(f"OK: {len(fields)} field(s), no overlaps, all boxes tall enough")



# ---- preview-boxes ----
PREVIEW_BOXES_DOC = "Draw the fields file's boxes on one page and render it to PNG: entry boxes red, label boxes blue.\nUse it to check placement before (or after) pdf.py fill-flat."
def preview_boxes_main(argv=None):
    ap = argparse.ArgumentParser(prog="pdf.py preview-boxes", description=PREVIEW_BOXES_DOC)
    ap.add_argument("pdf")
    ap.add_argument("fields")
    ap.add_argument("--page", type=int, required=True)
    ap.add_argument("-o", "--out", required=True, help="output .png")
    ap.add_argument("--max-side", type=int, default=1000)
    a = ap.parse_args(argv)

    from pypdf import PdfReader, PdfWriter
    from reportlab.pdfgen import canvas
    reader = open_reader(a.pdf)
    pages, fields = load_fields(a.fields)
    if a.page not in pages:
        die(f"page {a.page} not declared in the fields file")
    if a.page > len(reader.pages):
        die(f"PDF has only {len(reader.pages)} pages")
    w = PdfWriter()
    page = w.add_page(reader.pages[a.page - 1])
    mb = page.mediabox
    pw, ph = float(mb.width), float(mb.height)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(pw, ph))
    c.setLineWidth(1)
    n = 0
    for f in fields:
        if int(f["page"]) != a.page:
            continue
        for key, rgb in (("entry_box", (1, 0, 0)), ("label_box", (0, 0, 1))):
            if f.get(key):
                x0, y0, x1, y1 = to_pdf_box(f[key], pages[a.page], pw, ph)
                c.setStrokeColorRGB(*rgb)
                c.rect(x0, y0, x1 - x0, y1 - y0, stroke=1, fill=0)
        n += 1
    c.save()
    buf.seek(0)
    page.merge_translated_page(PdfReader(buf).pages[0], float(mb.left), float(mb.bottom))
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "p.pdf")
        with open(src, "wb") as fh:
            w.write(fh)
        prefix = os.path.splitext(a.out)[0]
        res = subprocess.run(["pdftoppm", "-png", "-singlefile", "-r", "150", "-scale-to", str(a.max_side),
                              src, prefix], capture_output=True, encoding="utf-8", errors="replace")
        if res.returncode != 0:
            die(f"pdftoppm failed: {res.stderr.strip()}")
    print(f"wrote {prefix}.png with {n} field(s): red = entry boxes, blue = label boxes")



# ---- fill-flat ----
FILL_FLAT_DOC = 'Fill a flat (non-fillable) form by drawing text into each entry_box with a reportlab overlay.\nCheckbox fields: set "text": "X" (or any mark) and an entry_box around the square.'
def hex_rgb(h):
    h = h.lstrip("#")
    if len(h) != 6:
        die(f"bad color '{h}', use #rrggbb")
    return tuple(int(h[k:k + 2], 16) / 255 for k in (0, 2, 4))


def fill_flat_main(argv=None):
    ap = argparse.ArgumentParser(prog="pdf.py fill-flat", description=FILL_FLAT_DOC)
    ap.add_argument("pdf")
    ap.add_argument("fields", help="fields JSON (see reference.md)")
    ap.add_argument("-o", "--out", required=True)
    a = ap.parse_args(argv)

    from pypdf import PdfReader, PdfWriter
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen import canvas

    reader = open_reader(a.pdf)
    pages, fields = load_fields(a.fields)
    writer = PdfWriter(clone_from=reader)
    added = 0
    for pno in sorted(pages):
        if pno > len(writer.pages):
            die(f"page {pno} does not exist (PDF has {len(writer.pages)})")
        todo = [f for f in fields if int(f["page"]) == pno and str(f.get("text", "")).strip()]
        if not todo:
            continue
        page = writer.pages[pno - 1]
        mb = page.mediabox
        pw, ph = float(mb.width), float(mb.height)
        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=(pw, ph))
        for f in todo:
            x0, y0, x1, y1 = to_pdf_box(f["entry_box"], pages[pno], pw, ph)
            text = str(f["text"])
            font = f.get("font", "Helvetica")
            size = float(f.get("font_size", 10))
            try:
                # shrink to fit the box width
                while size > 5 and stringWidth(text, font, size) > (x1 - x0) - 2:
                    size -= 0.5
            except KeyError:
                die(f"unknown font '{font}' (use Helvetica, Times-Roman, Courier ...)")
            c.setFont(font, size)
            c.setFillColorRGB(*hex_rgb(f.get("color", "#000000")))
            # baseline: vertically centered in the box
            baseline = y0 + ((y1 - y0) - size * 0.72) / 2
            if f.get("align") == "center" or len(text) == 1:
                c.drawCentredString((x0 + x1) / 2, baseline, text)
            else:
                c.drawString(x0 + 2, baseline, text)
            added += 1
        c.save()
        buf.seek(0)
        overlay = PdfReader(buf).pages[0]
        # undo page offset/rotation differences: overlay was drawn in a 0-origin box
        page.merge_translated_page(overlay, float(mb.left), float(mb.bottom), over=True)
    write_pdf(writer, a.out)
    print(f"wrote {a.out}: added {added} text item(s). Check it: pdf.py render {a.out} -o preview/")


COMMANDS = {"crop": crop_main, "watermark": watermark_main, "protect": protect_main, "optimize": optimize_main, "images": images_main, "convert": convert_main, "render": render_main, "layout": layout_main, "check-boxes": check_boxes_main, "preview-boxes": preview_boxes_main, "fill-flat": fill_flat_main}
