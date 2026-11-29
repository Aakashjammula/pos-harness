#!/usr/bin/env python3
"""Summarise a workbook: sheets, used range, header row, sample rows, formula cells,
merged ranges, defined names, external links. Read-only. Prints JSON.

Sample rows show cached values; a formula cell with no cached value shows as
"=FORMULA" so you can see the workbook has never been recalculated.
"""
import argparse
import json
import sys
import zipfile
from pathlib import Path


def jsonable(v):
    if v is None or isinstance(v, (int, float, bool, str)):
        return v
    return str(v)


def dumps(obj, ind=0):
    """JSON with dicts indented but rows / short items kept on one line."""
    pad = " " * ind
    if isinstance(obj, dict) and obj and ind < 6:
        items = [f'{pad} {json.dumps(k)}: {dumps(v, ind + 2).lstrip()}' for k, v in obj.items()]
        return pad + "{\n" + ",\n".join(items) + "\n" + pad + "}"
    if isinstance(obj, list) and obj and any(isinstance(x, (dict, list)) for x in obj) and ind < 6:
        return pad + "[\n" + ",\n".join(dumps(x, ind + 2) for x in obj) + "\n" + pad + "]"
    return pad + json.dumps(obj, ensure_ascii=False)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workbook")
    ap.add_argument("--sheet", help="only this sheet (default: all)")
    ap.add_argument("--rows", type=int, default=5, help="sample rows after the header (default 5)")
    ap.add_argument("--max-formulas", type=int, default=20,
                    help="formula cells to list per sheet (default 20)")
    a = ap.parse_args()

    path = Path(a.workbook)
    if not path.is_file():
        print(json.dumps({"error": f"file not found: {path}"}))
        return 1
    try:
        import openpyxl
        keep_vba = path.suffix.lower() == ".xlsm"
        wb_f = openpyxl.load_workbook(path, data_only=False, keep_vba=keep_vba)
        wb_v = openpyxl.load_workbook(path, data_only=True, keep_vba=keep_vba)
    except Exception as e:
        print(json.dumps({"error": f"cannot open workbook: {e}"}))
        return 1

    if a.sheet and a.sheet not in wb_f.sheetnames:
        print(json.dumps({"error": f"no sheet {a.sheet!r}; sheets are {wb_f.sheetnames}"}))
        return 1

    try:
        with zipfile.ZipFile(path) as z:
            ext_links = [n for n in z.namelist() if n.startswith("xl/externalLinks/")
                         and n.endswith(".xml")]
    except zipfile.BadZipFile:
        ext_links = []

    out = {"file": str(path), "sheets": wb_f.sheetnames,
           "defined_names": {k: v.attr_text for k, v in wb_f.defined_names.items()},
           "external_links": len(ext_links), "details": []}
    uncached_total = 0
    for name in ([a.sheet] if a.sheet else wb_f.sheetnames):
        ws, wv = wb_f[name], wb_v[name]
        info = {"sheet": name, "dimensions": ws.dimensions,
                "max_row": ws.max_row, "max_col": ws.max_column,
                "merged": [str(r) for r in ws.merged_cells.ranges][:20]}
        formulas, uncached = [], 0
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value.startswith("="):
                    cached = wv[c.coordinate].value
                    if cached is None:
                        uncached += 1
                    if len(formulas) < a.max_formulas:
                        formulas.append({"cell": c.coordinate, "formula": c.value,
                                         "cached": jsonable(cached)})
        n_formulas = sum(1 for row in ws.iter_rows() for c in row
                         if isinstance(c.value, str) and c.value.startswith("="))
        info["formula_count"] = n_formulas
        info["formulas_without_cached_value"] = uncached
        info["formulas"] = formulas
        uncached_total += uncached

        # header = first row with any non-empty cell
        rows = []
        header_row = None
        for r_idx, (frow, vrow) in enumerate(zip(ws.iter_rows(), wv.iter_rows()), start=1):
            vals = []
            for fc, vc in zip(frow, vrow):
                v = vc.value
                if v is None and isinstance(fc.value, str) and fc.value.startswith("="):
                    v = fc.value
                vals.append(jsonable(v))
            if header_row is None:
                if any(v not in (None, "") for v in vals):
                    header_row = r_idx
                    info["header_row"] = r_idx
                    info["header"] = vals
                continue
            rows.append(vals)
            if len(rows) >= a.rows:
                break
        info["sample_rows"] = rows
        out["details"].append(info)

    if uncached_total:
        out["note"] = (f"{uncached_total} formula cells have no cached value; "
                       "run recalc.py before reading values")
    print(dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
