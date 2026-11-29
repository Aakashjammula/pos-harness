#!/usr/bin/env python3
"""Change cells of an existing .xlsx/.xlsm from a Markdown spec, recalculate, check. Short output.

  edit.py book.xlsx spec.md [-o out.xlsx] [--force]
  edit.py book.xlsx - <<'EOF'
  ## Sales
  B3: 1500
  D1: **Profit**
  D2:D7: =B{r}-C{r}
  format: D 0.0%
  at: A12
  | **Total** | =SUM(B2:B7) |
  EOF

{r} = each row's number. format: a column (data rows) or a range like D2:D7.
at: puts the next table there (default: below the last used row).
A `## Name` that does not exist becomes a new sheet. Everything not named stays as it was.
Writes in place unless -o. Reports only errors the edit introduced (exit 1 if any).
--force: allow editing a workbook whose links to other files would be lost on recalc.
"""
import _paths  # noqa: E402  -- /file means the open folder's file
_paths.fix_argv()

import argparse
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import sheetspec as sp  # noqa: E402


def apply(wb, sections):
    for s in sections:
        name = s["name"]
        if s.get("implicit"):
            name = wb.sheetnames[0]
        if name not in wb.sheetnames:
            wb.create_sheet(name)
    names = wb.sheetnames
    for s in sections:
        ws = wb[wb.sheetnames[0] if s.get("implicit") else s["name"]]
        formats = []
        for item in s["items"]:
            kind = item[0]
            if kind == "cell":
                sp.write_cells(ws, item[1], item[2], names)
            elif kind == "table":
                rows, at = item[1], item[2]
                empty = ws.max_row == 1 and ws["A1"].value is None
                if at:
                    m = sp.ADDR.match(at)
                    top, left = int(m.group(2)), sp.col_index(m.group(1))
                else:
                    top, left = (1 if empty else ws.max_row + 1), 1
                sp.write_table(ws, rows, top, left, names, header=empty)
                if empty and len(rows) > 1:
                    ws.freeze_panes = "A2"
            elif kind == "format":
                formats.append(item[1:])
            elif kind == "from":
                rows = sp.read_delimited(item[1])
                empty = ws.max_row == 1 and ws["A1"].value is None
                sp.write_table(ws, rows, 1 if empty else ws.max_row + 1, 1, names, header=empty)
        for target, fmt in formats:
            sp.apply_format(ws, target, fmt)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workbook")
    ap.add_argument("spec", help="spec file, or - for stdin")
    ap.add_argument("-o", "--out", help="write here instead of in place")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    src = Path(a.workbook)
    if not src.is_file():
        print(f"error: file not found: {src}")
        return 2
    out = Path(a.out) if a.out else src
    if out.suffix.lower() not in (".xlsx", ".xlsm"):
        print("error: workbook must be .xlsx or .xlsm")
        return 2
    try:
        import openpyxl
        sections = sp.parse(sp.load_spec(a.spec))
        if not a.force:
            risky = sp.external_link_risk(src)
            if risky:
                print(f"error: links to other files with no saved value ({', '.join(risky[:5])}); "
                      "saving would break them. Copy their values first or pass --force.")
                return 2
        before = sp.error_cells(src)
        wb = openpyxl.load_workbook(src, keep_vba=src.suffix.lower() == ".xlsm")
        apply(wb, sections)
        wb.save(out)
    except (sp.SpecError, OSError, ValueError, KeyError) as e:
        print(f"error: {e}")
        return 2
    return sp.finish(out, "ok", before_errors=before)


if __name__ == "__main__":
    sys.exit(main())
