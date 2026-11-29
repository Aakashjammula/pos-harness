#!/usr/bin/env python3
"""Convert presentations with headless LibreOffice (throwaway profile each run).

  convert.py old.ppt                 # -> old.pptx next to it
  convert.py deck.pptx --to pdf      # -> deck.pdf
  convert.py deck.odp --to pptx --outdir out/

Prints the output path. Formats: pptx, pdf, odp, png (first slide only).
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import die, soffice_convert  # noqa: E402

FILTERS = {"pptx": "pptx:Impress MS PowerPoint 2007 XML", "pdf": "pdf", "odp": "odp", "png": "png"}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help=".ppt, .pptx, .potx, .odp, ...")
    ap.add_argument("--to", default="pptx", choices=sorted(FILTERS))
    ap.add_argument("--outdir", help="output folder (default: next to the input)")
    ap.add_argument("--timeout", type=int, default=180)
    a = ap.parse_args()
    if not os.path.isfile(a.input):
        die(f"file not found: {a.input}")
    outdir = a.outdir or os.path.dirname(os.path.abspath(a.input))
    os.makedirs(outdir, exist_ok=True)
    src_ext = os.path.splitext(a.input)[1].lower().lstrip(".")
    if src_ext == a.to and os.path.abspath(outdir) == os.path.dirname(os.path.abspath(a.input)):
        die("input and output would be the same file; pass --outdir")
    print(soffice_convert(a.input, FILTERS[a.to], outdir, timeout=a.timeout))


if __name__ == "__main__":
    main()
