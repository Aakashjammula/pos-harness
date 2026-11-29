#!/usr/bin/env python3
"""List cells with address, formula, cached value, number format, font colour and fill.

Use it to read a model fully (formula text AND last computed value side by side)
and to find the input cells an author marked by colour before editing.
Read-only. Prints JSON lines (one object per non-empty cell) or a JSON array.

Examples:
  cells.py book.xlsx --sheet Model --range A1:H40
  cells.py book.xlsx --inputs          # only cells with coloured font or a fill
  cells.py book.xlsx --formulas-only
"""
import argparse
import json
import sys
from pathlib import Path


def colour(c):
    """Return 'RRGGBB' / 'theme:N' / None for an openpyxl Color."""
    if c is None:
        return None
    if c.type == "rgb" and isinstance(c.rgb, str):
        rgb = c.rgb[-6:].upper()
        return None if rgb == "000000" else rgb
    if c.type == "theme":
        return None if c.theme == 1 else f"theme:{c.theme}"  # theme 1 = default text colour
    if c.type == "indexed" and c.indexed not in (64, 8):  # 64 = system default, 8 = black
        return f"indexed:{c.indexed}"
    return None


def fill_of(cell):
    f = cell.fill
    if f is None or f.fill_type in (None, "none"):
        return None
    col = colour(f.fgColor) or colour(f.start_color)
    return col or f.fill_type


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workbook")
    ap.add_argument("--sheet", help="sheet name (default: all sheets)")
    ap.add_argument("--range", help="cell range like A1:F30 (needs --sheet or uses first sheet)")
    ap.add_argument("--inputs", action="store_true",
                    help="only constant cells with a non-black font colour or a fill")
    ap.add_argument("--formulas-only", action="store_true", help="only formula cells")
    ap.add_argument("--limit", type=int, default=500, help="max cells to print (default 500)")
    ap.add_argument("--array", action="store_true", help="print one JSON array instead of lines")
    a = ap.parse_args()

    path = Path(a.workbook)
    if not path.is_file():
        print(json.dumps({"error": f"file not found: {path}"}))
        return 1
    try:
        import openpyxl
        wb_f = openpyxl.load_workbook(path, data_only=False)
        wb_v = openpyxl.load_workbook(path, data_only=True)
    except Exception as e:
        print(json.dumps({"error": f"cannot open workbook: {e}"}))
        return 1

    sheets = wb_f.sheetnames
    if a.sheet:
        if a.sheet not in sheets:
            print(json.dumps({"error": f"no sheet {a.sheet!r}; sheets are {sheets}"}))
            return 1
        sheets = [a.sheet]
    elif a.range:
        sheets = sheets[:1]

    found, total = [], 0
    for name in sheets:
        ws, wv = wb_f[name], wb_v[name]
        try:
            rows = ws[a.range] if a.range else ws.iter_rows()
        except ValueError as e:
            print(json.dumps({"error": f"bad range {a.range!r}: {e}"}))
            return 1
        if a.range and not isinstance(rows, tuple):
            rows = ((rows,),)
        elif a.range and rows and not isinstance(rows[0], tuple):
            rows = (rows,)
        for row in rows:
            for c in row:
                if c.value is None or type(c).__name__ == "MergedCell":
                    continue
                is_formula = isinstance(c.value, str) and c.value.startswith("=")
                if a.formulas_only and not is_formula:
                    continue
                font = colour(c.font.color) if c.font else None
                fill = fill_of(c)
                if a.inputs and (is_formula or not (font or fill)):
                    continue
                rec = {"sheet": name, "cell": c.coordinate}
                if is_formula:
                    rec["formula"] = c.value
                    cached = wv[c.coordinate].value
                    rec["value"] = cached if isinstance(cached, (int, float, str, bool, type(None))) else str(cached)
                else:
                    v = c.value
                    rec["value"] = v if isinstance(v, (int, float, str, bool)) else str(v)
                if c.number_format and c.number_format != "General":
                    rec["format"] = c.number_format
                if font:
                    rec["font_color"] = font
                if fill:
                    rec["fill"] = fill
                if c.comment:
                    rec["comment"] = c.comment.text
                total += 1
                if len(found) < a.limit:
                    found.append(rec)

    if a.array:
        print("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in found) + "\n]")
    else:
        for r in found:
            print(json.dumps(r, ensure_ascii=False))
    if total > len(found):
        print(f"... {total - len(found)} more cells not shown (raise --limit)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
