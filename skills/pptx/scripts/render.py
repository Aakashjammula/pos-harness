#!/usr/bin/env python3
"""Render slides to PNG images (LibreOffice -> PDF -> pdftoppm), and optionally a labelled
contact-sheet grid for a quick overview.

  render.py deck.pptx out/                 # out/deck-01.png, out/deck-02.png ...
  render.py deck.pptx out/ --slides 2,5    # only those slides
  render.py deck.pptx out/ --grid          # also out/deck-grid.png (several if the deck is big)

Old images with the same prefix are deleted first, so files never mix renders.
Prints JSON with the paths written. Hidden slides are not rendered; in the grid they show
as a crossed-out tile so the numbers stay right.
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import die, is_hidden, open_pres, soffice_convert  # noqa: E402


def parse_range(spec, n):
    out = set()
    for part in spec.split(","):
        lo, _, hi = part.strip().partition("-")
        try:
            out.update(range(int(lo), int(hi or lo) + 1))
        except ValueError:
            die(f"bad --slides value: {spec}")
    bad = [i for i in out if i < 1 or i > n]
    if bad:
        die(f"slides {bad} out of range 1..{n}")
    return sorted(out)


def make_grids(tiles, out_prefix, cols, tile_w=400):
    """tiles: list of (label, png_path or None). Returns grid file paths."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        print("warning: Pillow not installed; skipping --grid", file=sys.stderr)
        return []
    first = next((p for _, p in tiles if p), None)
    if not first:
        return []
    with Image.open(first) as im:
        ratio = im.height / im.width
    tile_h = int(tile_w * ratio)
    label_h, pad = 28, 12
    per = cols * (cols + 1)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 16)
    except OSError:
        font = ImageFont.load_default()
    paths = []
    chunks = [tiles[i:i + per] for i in range(0, len(tiles), per)]
    for gi, chunk in enumerate(chunks, 1):
        rows = (len(chunk) + cols - 1) // cols
        W = pad + cols * (tile_w + pad)
        H = pad + rows * (tile_h + label_h + pad)
        sheet = Image.new("RGB", (W, H), "white")
        d = ImageDraw.Draw(sheet)
        for k, (label, path) in enumerate(chunk):
            r, c = divmod(k, cols)
            x = pad + c * (tile_w + pad)
            y = pad + r * (tile_h + label_h + pad)
            d.text((x, y + 4), label, fill="black", font=font)
            ty = y + label_h
            if path:
                with Image.open(path) as im:
                    sheet.paste(im.convert("RGB").resize((tile_w, tile_h)), (x, ty))
            else:
                d.rectangle([x, ty, x + tile_w, ty + tile_h], fill="#eeeeee")
                d.line([x, ty, x + tile_w, ty + tile_h], fill="#999999", width=3)
                d.line([x, ty + tile_h, x + tile_w, ty], fill="#999999", width=3)
            d.rectangle([x, ty, x + tile_w - 1, ty + tile_h - 1], outline="#888888")
        suffix = "" if len(chunks) == 1 else f"-{gi}"
        p = f"{out_prefix}-grid{suffix}.png"
        sheet.save(p)
        paths.append(p)
    return paths


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("deck", help=".pptx/.potx/.ppt/.odp file")
    ap.add_argument("outdir", help="folder for the images")
    ap.add_argument("--slides", help="only these slide numbers, e.g. 1,3-4")
    ap.add_argument("--dpi", type=int, default=110, help="resolution (default 110; 150 for close QA)")
    ap.add_argument("--grid", action="store_true", help="also write a labelled contact sheet")
    ap.add_argument("--cols", type=int, default=3, help="grid columns, 1-6 (default 3)")
    ap.add_argument("--prefix", help="file name prefix (default: deck name)")
    ap.add_argument("--keep-pdf", action="store_true", help="keep the intermediate PDF in outdir")
    a = ap.parse_args()
    if not os.path.isfile(a.deck):
        die(f"file not found: {a.deck}")
    if not shutil.which("pdftoppm"):
        die("pdftoppm not found (install poppler-utils)")
    if not 1 <= a.cols <= 6:
        die("--cols must be 1..6")
    os.makedirs(a.outdir, exist_ok=True)
    prefix = a.prefix or os.path.splitext(os.path.basename(a.deck))[0]
    out_prefix = os.path.join(os.path.abspath(a.outdir), prefix)

    # which slides are hidden (LibreOffice skips them in PDF export)
    hidden = []
    if a.deck.lower().endswith((".pptx", ".potx", ".pptm")):
        prs = open_pres(a.deck)
        hidden = [is_hidden(s) for s in prs.slides]
        names = [s.part.partname.split("/")[-1] for s in prs.slides]
    work = tempfile.mkdtemp(prefix="pptx-render-")
    try:
        pdf = soffice_convert(a.deck, "pdf", work)
        info = subprocess.run(["pdfinfo", pdf], capture_output=True, encoding="utf-8", errors="replace")
        m = re.search(r"Pages:\s+(\d+)", info.stdout or "")
        pages = int(m.group(1)) if m else None
        if not hidden:
            hidden = [False] * (pages or 0)
            names = [f"slide{i}" for i in range(1, len(hidden) + 1)]
        visible = [i + 1 for i, h in enumerate(hidden) if not h]
        if pages is not None and pages != len(visible):
            die(f"PDF has {pages} pages but deck has {len(visible)} visible slides; refusing to mislabel")
        page_of = {s: p for p, s in enumerate(visible, 1)}  # slide number -> pdf page

        wanted = parse_range(a.slides, len(hidden)) if a.slides else list(range(1, len(hidden) + 1))
        mine = re.compile(re.escape(os.path.basename(out_prefix)) + r"-(\d+|grid(-\d+)?)\.png$")
        for old in glob.glob(glob.escape(out_prefix) + "-*.png"):
            if mine.match(os.path.basename(old)):
                os.remove(old)

        written, skipped, tiles = [], [], []
        width = len(str(len(hidden)))
        for s in wanted:
            if s not in page_of:
                skipped.append(s)
                tiles.append((f"{s} {names[s-1]} (hidden)", None))
                continue
            pg = page_of[s]
            target = f"{out_prefix}-{str(s).zfill(width)}"
            r = subprocess.run(["pdftoppm", "-png", "-r", str(a.dpi), "-f", str(pg), "-l", str(pg),
                                "-singlefile", pdf, target], capture_output=True, encoding="utf-8", errors="replace")
            if r.returncode != 0:
                die(f"pdftoppm failed: {r.stderr.strip()}")
            written.append(target + ".png")
            tiles.append((f"{s}  {names[s-1]}", target + ".png"))
        grids = make_grids(tiles, out_prefix, a.cols) if a.grid else []
        if a.keep_pdf:
            shutil.copy(pdf, out_prefix + ".pdf")
        print(json.dumps({"images": written, "hidden_skipped": skipped, "grids": grids}, indent=2))
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
