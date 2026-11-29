#!/usr/bin/env python3
"""Compact look at a workbook (or csv/tsv): sheets, size, first rows as a Markdown table
with cell addresses, formulas. At most ~40 lines.

  read.py book.xlsx                    # every sheet, first rows of each
  read.py book.xlsx --sheet Sales --range A1:F30
  read.py book.xlsx --sheet Sales --full   # all rows; >200 rows go to a .md file (path printed)

Columns are labelled by letter and rows by number, so `B7` in the table is cell B7.
Values are the saved results of formulas; formulas are listed under the table.
"""
import _paths  # noqa: E402  -- /file means the open folder's file
_paths.fix_argv()

import argparse
import csv
import re
import sys
from pathlib import Path

INLINE_MAX = 200
CELL_W = 40


def show(v):
    if v is None:
        return ""
    if isinstance(v, float):
        v = f"{v:.10g}"
    if hasattr(v, "isoformat"):
        v = v.isoformat().replace("T00:00:00", "")
    s = str(v).replace("|", "\\|").replace("\n", " ")
    return s if len(s) <= CELL_W else s[:CELL_W - 1] + "…"


def md_table(grid, first_row, first_col):
    from openpyxl.utils import get_column_letter
    width = max((len(r) for r in grid), default=0)
    cols = [get_column_letter(first_col + i) for i in range(width)]
    out = ["| | " + " | ".join(cols) + " |", "|---" * (width + 1) + "|"]
    for i, r in enumerate(grid):
        out.append(f"| {first_row + i} | " + " | ".join(show(v) for v in r)
                   + " |" + "  |" * (width - len(r)))
    return out


def load_delimited(path):
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    delim = "\t" if path.suffix.lower() == ".tsv" else ","
    if path.suffix.lower() != ".tsv" and text.strip():
        try:
            delim = csv.Sniffer().sniff(text[:4096], ",;\t|").delimiter
        except csv.Error:
            pass
    return list(csv.reader(text.splitlines(), delimiter=delim))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--sheet")
    ap.add_argument("--range", help="e.g. A1:D20")
    ap.add_argument("--rows", type=int, default=10, help="rows per sheet (default 10)")
    ap.add_argument("--full", action="store_true", help="all rows of the sheet/range")
    a = ap.parse_args()
    path = Path(a.file)
    if not path.is_file():
        print(f"error: file not found: {path}")
        return 1

    if path.suffix.lower() in (".csv", ".tsv", ".txt"):
        rows = load_delimited(path)
        sheets = [(path.stem, rows, [], 1, 1)]
        print(f"{path.name}: {len(rows)} rows x {max((len(r) for r in rows), default=0)} cols")
    else:
        try:
            import openpyxl
            from openpyxl.utils import range_boundaries
            wf = openpyxl.load_workbook(path, data_only=False)
            wv = openpyxl.load_workbook(path, data_only=True)
        except Exception as e:
            print(f"error: cannot open workbook: {e}")
            return 1
        if a.sheet and a.sheet not in wf.sheetnames:
            print(f"error: no sheet {a.sheet!r}; sheets: {', '.join(wf.sheetnames)}")
            return 1
        names = [a.sheet] if a.sheet else wf.sheetnames
        print(f"{path.name}: {len(wf.sheetnames)} sheet(s): "
              + ", ".join(f"{n} ({wf[n].dimensions})" for n in wf.sheetnames))
        sheets = []
        for n in names[:6]:
            ws, vs = wf[n], wv[n]
            if a.range:
                try:
                    c1, r1, c2, r2 = range_boundaries(a.range.upper())
                except ValueError:
                    print(f"error: bad range {a.range!r}")
                    return 1
            else:
                c1, r1, c2, r2 = ws.min_column, ws.min_row, ws.max_column, ws.max_row
            grid, formulas = [], []
            for fr, vr in zip(ws.iter_rows(min_row=r1, max_row=r2, min_col=c1, max_col=c2),
                              vs.iter_rows(min_row=r1, max_row=r2, min_col=c1, max_col=c2)):
                row = []
                for fc, vc in zip(fr, vr):
                    v = vc.value
                    if isinstance(fc.value, str) and fc.value.startswith("="):
                        formulas.append((fc.coordinate, fc.value, v))
                        if v is None:
                            v = fc.value  # never recalculated: show the formula
                    row.append(v)
                while row and row[-1] is None:
                    row.pop()
                grid.append(row)
            sheets.append((n, grid, formulas, r1, c1))
        if len(names) > 6:
            print(f"(showing 6 of {len(names)} sheets; use --sheet)")

    per = a.rows if len(sheets) == 1 else max(3, min(a.rows, 24 // len(sheets)))
    for name, grid, formulas, r1, c1 in sheets:
        if len(sheets) > 1 or not path.suffix.lower() in (".csv", ".tsv", ".txt"):
            print(f"\n## {name}" + (f" - {len(formulas)} formulas" if formulas else ""))
        limit = len(grid) if a.full else per
        lines = md_table(grid[:limit], r1, c1)
        if a.full and len(grid) > INLINE_MAX:
            safe = re.sub(r"[^\w.-]+", "_", name)
            dest = Path.cwd() / f"{path.stem}-{safe}.md"
            try:
                dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
                print(f"{len(grid)} rows written to {dest}")
            except OSError as e:
                print(f"error: could not write {dest}: {e}; showing first {per}")
                print("\n".join(lines[:per + 2]))
        else:
            print("\n".join(lines))
            if len(grid) > limit:
                print(f"(+{len(grid) - limit} more rows: --full or --range)")
        if formulas:
            uncached = sum(1 for _, _, v in formulas if v is None)
            shown = formulas[:5] if len(sheets) == 1 else formulas[:2]
            print("formulas: " + "; ".join(f"{c} {f} -> {show(v)}" for c, f, v in shown)
                  + (f"; +{len(formulas) - len(shown)} more" if len(formulas) > len(shown) else ""))
            if uncached:
                print(f"note: {uncached} formulas have no saved value (never recalculated)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
