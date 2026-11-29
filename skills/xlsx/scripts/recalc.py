#!/usr/bin/env python3
"""Recalculate every formula in a workbook with headless LibreOffice, then report error cells.

The file is overwritten IN PLACE with computed (cached) values.
Prints JSON. Exit 0 = recalculation ran (check "status": "clean" or "errors_present").
Exit 1 = could not run (JSON has only "error").
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.dont_write_bytecode = True  # skill folder may be read-only
sys.path.insert(0, str(Path(__file__).resolve().parent))
from soffice_run import find_soffice, run_soffice  # noqa: E402

ERROR_TOKENS = ("#DIV/0!", "#REF!", "#VALUE!", "#NAME?", "#NULL!", "#NUM!", "#N/A",
                "#SPILL!", "#CALC!", "Err:")
MAX_CELLS = 100

# LibreOffice export filter per extension (format:FilterName).
FILTERS = {
    ".xlsx": "xlsx:Calc MS Excel 2007 XML",
    ".xlsm": "xlsm:Calc MS Excel 2007 VBA XML",
    ".xltx": "xltx:Calc MS Excel 2007 XML Template",
}

EXT_REF = re.compile(r"\[\d+\]")


def fail(msg):
    print(json.dumps({"error": msg}, indent=2))
    sys.exit(1)


def external_link_risk(path):
    """Cells whose formula points at another workbook and have no cached value."""
    try:
        with zipfile.ZipFile(path) as z:
            if not any(n.startswith("xl/externalLinks/") for n in z.namelist()):
                return []
    except zipfile.BadZipFile:
        return []
    import openpyxl
    wb_f = openpyxl.load_workbook(path, data_only=False)
    wb_v = openpyxl.load_workbook(path, data_only=True)
    ext_names = set()
    for name, dn in wb_f.defined_names.items():
        if dn.attr_text and EXT_REF.search(dn.attr_text):
            ext_names.add(name.upper())
    risky = []
    for ws in wb_f.worksheets:
        wv = wb_v[ws.title]
        for row in ws.iter_rows():
            for c in row:
                f = c.value
                if not (isinstance(f, str) and f.startswith("=")):
                    continue
                uses_ext = EXT_REF.search(f) or any(
                    re.search(rf"\b{re.escape(n)}\b", f.upper()) for n in ext_names)
                if uses_ext and wv[c.coordinate].value is None:
                    risky.append(f"{ws.title}!{c.coordinate}")
    return risky


def scan(path):
    import openpyxl
    wb_f = openpyxl.load_workbook(path, data_only=False)
    formulas = 0
    for ws in wb_f.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value.startswith("="):
                    formulas += 1
                elif c.data_type == "f":
                    formulas += 1
    wb_v = openpyxl.load_workbook(path, data_only=True)
    found = {}
    for ws in wb_v.worksheets:
        for row in ws.iter_rows():
            for c in row:
                v = c.value
                if isinstance(v, str) and v.startswith(ERROR_TOKENS):
                    key = v if not v.startswith("Err:") else v.strip()
                    found.setdefault(key, []).append(f"{ws.title}!{c.coordinate}")
    errors = {}
    total = 0
    for tok, cells in sorted(found.items()):
        total += len(cells)
        errors[tok] = {"count": len(cells), "cells": cells[:MAX_CELLS],
                       "omitted": max(0, len(cells) - MAX_CELLS)}
    return {"status": "errors_present" if total else "clean",
            "formula_count": formulas, "error_count": total, "errors": errors}


def recalculate(path, timeout=30):
    """Recalculate `path` in place with LibreOffice. Raises RuntimeError on failure."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in FILTERS:
        raise RuntimeError(f"unsupported extension {ext}; use one of {', '.join(FILTERS)}")
    if not find_soffice():
        raise RuntimeError("soffice (LibreOffice) not found on PATH; install LibreOffice")
    before = (path.stat().st_mtime_ns, path.stat().st_size)
    outdir = tempfile.mkdtemp(prefix="recalc-out-")
    try:
        try:
            code, out = run_soffice(["--calc", "--convert-to", FILTERS[ext],
                                     "--outdir", outdir, str(path.resolve())],
                                    timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"LibreOffice timed out after {timeout}s (try --timeout 120)")
        if code != 0:
            raise RuntimeError(f"soffice exited with code {code}: {out.strip()[-500:]}")
        result = Path(outdir) / path.name
        if not result.is_file() or result.stat().st_size == 0:
            raise RuntimeError("soffice produced no output file (is another LibreOffice "
                               f"instance running? output: {out.strip()[-300:]})")
        if (path.stat().st_mtime_ns, path.stat().st_size) != before:
            raise RuntimeError("input file changed while recalculating; not overwriting")
        shutil.copyfile(result, path)
    finally:
        shutil.rmtree(outdir, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workbook", help="path to .xlsx/.xlsm/.xltx file")
    ap.add_argument("--timeout", type=int, default=30, help="seconds for LibreOffice (default 30)")
    ap.add_argument("--force", action="store_true",
                    help="recalculate even if external-workbook links would be broken")
    a = ap.parse_args()

    path = Path(a.workbook)
    if not path.is_file():
        fail(f"file not found: {path}")
    if not os.access(path, os.W_OK):
        fail(f"file not writable: {path}")
    ext = path.suffix.lower()
    if ext not in FILTERS:
        fail(f"unsupported extension {ext}; use one of {', '.join(FILTERS)}")
    if not find_soffice():
        fail("soffice (LibreOffice) not found on PATH; install LibreOffice")

    if ext in (".xlsx", ".xlsm", ".xltx") and not a.force:
        try:
            risky = external_link_risk(path)
        except Exception as e:  # unreadable file: let LibreOffice try, scan will report
            risky = []
            print(f"warning: link check skipped: {e}", file=sys.stderr)
        if risky:
            print(json.dumps({
                "error": "workbook links to other files and these cells have no cached value; "
                         "recalculating would turn them into #NAME? and drop the links. "
                         "Restore their values first or pass --force.",
                "cells": risky[:MAX_CELLS], "omitted": max(0, len(risky) - MAX_CELLS)}, indent=2))
            sys.exit(1)

    try:
        recalculate(path, a.timeout)
    except RuntimeError as e:
        fail(str(e))

    try:
        report = scan(path)
    except Exception as e:
        fail(f"recalculated, but could not re-read workbook: {e}")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
